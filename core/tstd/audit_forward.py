"""The audit log forwarded with no server (TD-5422, ENTERPRISE-02).

``audit.forward`` in config.yaml is ``off`` (the default), ``jsonl`` or
``oslog``. Off, nothing is written anywhere but audit.db. Otherwise every row
committed to audit.db is forwarded right after its transaction commits
(:meth:`tstd.audit_chain.Chain.transaction`), never before and never instead,
so a row is forwarded exactly as stored, with its stored hash.

One forwarded row is one JSON object, one line::

    {"table": "tool_calls", "rowid": 7, "row": {...}, "prev_hash": "…",
     "row_hash": "…", "mac": "…", "key_id": "…", "redacted": false}

``row`` holds the row's data columns as stored, each text passed through the
credential redactor (as the audit export does); ``redacted`` says whether the
redactor changed any of them. ``prev_hash``, ``row_hash``, ``mac`` and
``key_id`` are the row's chain columns as stored. So each line's ``row_hash``
is the one audit.db holds for that table and rowid, and each line's
``prev_hash`` is the ``row_hash`` of the line before it from the same table.
When ``redacted`` is false the line checks on its own too: ``row_hash`` is
SHA-256 of ``prev_hash``, a newline and the canonical JSON of ``rowid`` and
``row`` (:func:`tstd.audit_hash.row_hash`).

- ``jsonl``: appended to ``audit.jsonl`` in the data folder, beside audit.db.
  It is created owner-only (0600) and made 0600 again whenever it is opened
  (on Windows it takes the data folder's permissions instead). It is never
  opened through a link, and anything at that name that is not a regular file
  (a link, a FIFO) is never written: each row counts as a failed forward. A
  line a full disk cut short is ended with a newline before the next one.
  A line that would take it past :data:`ROTATE_BYTES` first moves it to
  ``audit.jsonl.1`` (renamed, so its mode stays), and the file kept before
  that is removed (:data:`KEEP_ROTATED`). A data folder written by a newer
  TST Desk is not changed by this build (UPGRADE-02), so nothing is
  appended there: each row counts as a failed forward.
- ``oslog``: one entry per row in this computer's own log
  (:mod:`tstd.audit_forward_os`): the local syslog socket on Linux and macOS,
  the Event Log on Windows. A send never waits: a row the OS log refuses
  (too long, its queue full) fails alone, and the batch's other rows go on.
  The OS log is read by more people than the data folder (on Linux the
  system journal: the ``adm`` and ``systemd-journal`` groups; on Windows the
  Application event log: normally any local user), so this copies the
  audit's tool arguments, commands and paths, redacted, somewhere wider.

Nothing is sent over the network: the file is local, and the OS log is reached
through a UNIX socket or the Windows API, never an address.

A forward that fails (a full disk, no log socket) never stops or undoes the
audit write, which has already committed: the rows it could not forward are
counted (:attr:`AuditForward.failed`) and a warning is logged naming the mode,
the error's type and how many failed, never a row's content. While forwards
keep failing, only the first failure is logged; the first success after them
logs how many failed in between.

What a forward does not cover: a crash between the audit commit and the
forward loses those rows from the forward (never from audit.db), which a
reader sees as a ``prev_hash`` that is not the last ``row_hash`` it has for
that table; and when audit.db is set aside and a new database started, its
rowids start again from 1.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from .audit_forward_os import OsLog, open_os_log
from .audit_insert import Committed
from .audit_schema import CHAIN_COLUMNS
from .data_version import read_only
from .logging import get_logger, redact_structure

log = get_logger("tstd.audit_forward")

ForwardMode = Literal["off", "jsonl", "oslog"]
JSONL_NAME = "audit.jsonl"
#: My choice: 10 MiB, a common log-rotation size that a log shipper tails
#: without the file turning over every few minutes.
ROTATE_BYTES = 10 * 1024 * 1024
#: My choice: one rotated file, so a shipper still reading the old file when
#: it turns over can finish it; audit.db keeps every row anyway.
KEEP_ROTATED = 1
# Read and write, to see whether the file ends in a newline. O_NONBLOCK: a FIFO
# put there never blocks the open (it is then refused as not a regular file).
# O_NOFOLLOW: a link put there is never followed.
_FLAGS = (
    os.O_RDWR
    | os.O_APPEND
    | os.O_CREAT
    | getattr(os, "O_BINARY", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_NOFOLLOW", 0)
)


class ReadOnlyFolder(OSError):
    """The data folder was written by a newer TST Desk: this build changes nothing in it."""


class NotRegularFile(OSError):
    """``audit.jsonl`` is a link, a FIFO or anything but a regular file: never written."""


def _write_all(fd: int, data: bytes) -> int:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]
    return len(data)


def _last_byte(fd: int, size: int) -> bytes:
    os.lseek(fd, size - 1, os.SEEK_SET)  # O_APPEND writes still go to the end
    return os.read(fd, 1)


def _value(value: Any) -> Any:
    # A BLOB as the row hash writes it (audit_hash.canonical), so it hashes alike.
    if isinstance(value, bytes | bytearray | memoryview):
        return {"blob": bytes(value).hex()}
    return value


def record(row: Committed) -> dict[str, Any]:
    """One committed row as forwarded: its data redacted, its chain columns as stored."""
    data = {c: _value(v) for c, v in row.row.items() if c not in CHAIN_COLUMNS}
    clean = redact_structure(data)
    return {
        "table": row.table,
        "rowid": row.rowid,
        "row": clean,
        **{c: row.row.get(c) for c in CHAIN_COLUMNS},
        "redacted": clean != data,
    }


def line(row: Committed) -> str:
    """:func:`record` as one JSON line, without its newline."""
    return json.dumps(record(row), ensure_ascii=False, separators=(",", ":"))


class _Jsonl:
    """``audit.jsonl``, opened for one batch of rows, rotated by size."""

    def __init__(self, folder: Path) -> None:
        self._path = folder / JSONL_NAME
        self._fd: int | None = None
        self._size = 0

    def _open(self) -> int:
        """The file, owner-only, ending in a newline; a link or anything not a file is refused.

        The tail is checked so a line a full disk cut short is ended before
        the next one, which would otherwise be lost on the same line.
        """
        if self._path.is_symlink():  # where there is no O_NOFOLLOW (Windows)
            raise NotRegularFile(f"{JSONL_NAME} is a link; it is not followed")
        fd = os.open(self._path, _FLAGS, 0o600)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise NotRegularFile(f"{JSONL_NAME} is not a regular file")
            if os.name != "nt" and st.st_mode & 0o777 != 0o600:
                os.fchmod(fd, 0o600)
            self._size = st.st_size
            if self._size and _last_byte(fd, self._size) != b"\n":
                self._size += _write_all(fd, b"\n")
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _rotate(self) -> None:
        """``audit.jsonl`` becomes ``audit.jsonl.1``, each older one moves up, the last goes."""
        self.close()
        oldest = self._path.with_name(f"{JSONL_NAME}.{KEEP_ROTATED}")
        with contextlib.suppress(FileNotFoundError):
            oldest.unlink()
        for n in range(KEEP_ROTATED - 1, 0, -1):
            with contextlib.suppress(FileNotFoundError):
                os.replace(
                    self._path.with_name(f"{JSONL_NAME}.{n}"),
                    self._path.with_name(f"{JSONL_NAME}.{n + 1}"),
                )
        os.replace(self._path, self._path.with_name(f"{JSONL_NAME}.1"))

    def put(self, text: str) -> None:
        data = (text + "\n").encode("utf-8", "surrogatepass")
        if self._fd is None:
            self._fd = self._open()
        if self._size and self._size + len(data) > ROTATE_BYTES:
            self._rotate()
            self._fd = self._open()
        self._size += _write_all(self._fd, data)

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


class AuditForward:
    """Forwards committed audit rows as ``audit.forward`` says. Thread-safe; never raises."""

    def __init__(self, folder: Path | None, mode: str = "off") -> None:
        self._folder = folder
        self._mode = mode
        self._lock = threading.Lock()
        self._os_log: OsLog | None = None
        #: Rows that could not be forwarded since this process started.
        self.failed = 0
        self._streak = 0

    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        """Apply ``audit.forward`` (at start and on every config reload)."""
        with self._lock:
            if mode != self._mode and self._os_log is not None:
                self._os_log.close()
                self._os_log = None
            self._mode = mode

    def close(self) -> None:
        """Let go of the OS log; a later row opens it again."""
        with self._lock:
            if self._os_log is not None:
                self._os_log.close()
                self._os_log = None

    def send(self, rows: Sequence[Committed]) -> None:
        """Forward *rows*, already committed, in order. Off (or any other mode) does nothing."""
        with self._lock:
            mode = self._mode
            if mode not in ("jsonl", "oslog") or not rows:
                return
            if mode == "oslog":
                self._to_os_log(rows)
                return
            try:
                self._to_jsonl(rows)
            except _Partial as stopped:
                cause = stopped.__cause__
                why = cause if isinstance(cause, Exception) else stopped
                self._failed(mode, len(rows) - stopped.done, why)
                return
            except Exception as exc:
                self._failed(mode, len(rows), exc)
                return
            self._sent(mode)

    def _to_jsonl(self, rows: Sequence[Committed]) -> None:
        if self._folder is None:
            raise ReadOnlyFolder("this run has no data folder to write audit.jsonl in")
        if read_only() is not None:
            raise ReadOnlyFolder("this data folder was written by a newer TST Desk")
        sink = _Jsonl(self._folder)
        done = 0
        try:
            for row in rows:
                sink.put(line(row))
                done += 1
        except Exception as exc:
            raise _Partial(done) from exc
        finally:
            sink.close()

    def _to_os_log(self, rows: Sequence[Committed]) -> None:
        """One entry per row; a row the OS log refuses (too long, its queue full) fails alone."""
        try:
            if self._os_log is None:
                self._os_log = open_os_log()
            os_log = self._os_log
        except Exception as exc:
            self._failed("oslog", len(rows), exc)
            return
        failed = 0
        why: Exception | None = None
        for row in rows:
            try:
                os_log.put(line(row))
            except Exception as exc:
                failed += 1
                why = exc
        if why is None:
            self._sent("oslog")
            return
        self._failed("oslog", failed, why)
        os_log.close()
        self._os_log = None  # opened again for the next rows

    def _failed(self, mode: str, count: int, exc: Exception) -> None:
        self.failed += count
        self._streak += count
        if self._streak == count:  # the first failure since the last success
            log.warning(
                "audit forward failed; the audit log itself is unaffected",
                extra={
                    "extra_fields": {
                        "mode": mode,
                        "rows": count,
                        "error": type(exc).__name__,
                        "errno": getattr(exc, "errno", None),
                    }
                },
            )

    def _sent(self, mode: str) -> None:
        if self._streak:
            log.info(
                "audit forward works again",
                extra={"extra_fields": {"mode": mode, "failed_meanwhile": self._streak}},
            )
            self._streak = 0


class _Partial(Exception):
    """A batch stopped after ``done`` rows; the cause is why."""

    def __init__(self, done: int) -> None:
        super().__init__(f"{done} rows forwarded before the failure")
        self.done = done
