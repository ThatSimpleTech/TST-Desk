"""Audit write ops a lock kept from landing (TD-5420, review rounds 6 and 7).

When any lock or busy error is raised anywhere in a write op (opening the
path, checking its structure, the transaction itself), the whole op is
kept here, in order, and the error is raised. The kept ops are written,
oldest first, before the next write; a lock again keeps the new op behind
them. A spend read counts them (:func:`tstd.audit_ops.kept_spend`).

At close, whatever still cannot be written goes to ``audit.pending.jsonl``
in the data folder (0600, written whole to a temporary file, flushed to
disk, then renamed over), and the daemon writes those first at its next
start, then removes the file. Nothing is dropped silently: an op that
could not be kept (the cap, a journal that could not be written) or that
can never be written is counted, and Doctor fails naming how many.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import threading
from collections import deque
from collections.abc import Iterator
from pathlib import Path

from .audit_ops import WriteOp, from_json, to_json
from .logging import get_logger
from .store_recovery import stamp

log = get_logger("tstd.audit_pending")

#: Write ops kept at most; past it a new one cannot be kept, and is counted.
MAX_PENDING = 10_000
JOURNAL_FILE = "audit.pending.jsonl"


class PendingWrites:
    """Kept write ops, oldest first, and how many could not be kept; thread-safe."""

    def __init__(self) -> None:
        self._ops: deque[WriteOp] = deque()
        self._lock = threading.RLock()
        #: Ops that could not be kept, or could never be written: Doctor fails on it.
        self.lost = 0

    def __len__(self) -> int:
        return len(self._ops)

    def __iter__(self) -> Iterator[WriteOp]:
        with self._lock:
            return iter(list(self._ops))

    def keep(self, op: WriteOp) -> None:
        with self._lock:
            if len(self._ops) >= MAX_PENDING:
                self.lose(1, "an audit write could not be kept: too many are waiting")
                return
            self._ops.append(op)

    def keep_first(self, ops: list[WriteOp]) -> None:
        """Put ``ops`` (from the journal) ahead of any kept now; past the cap they are counted."""
        with self._lock:
            room = max(0, MAX_PENDING - len(self._ops))
            if len(ops) > room:
                self.lose(len(ops) - room, "audit writes from the journal could not be kept")
            self._ops.extendleft(reversed(ops[:room]))

    def head(self) -> WriteOp | None:
        with self._lock:
            return self._ops[0] if self._ops else None

    def done(self, op: WriteOp) -> None:
        """``op``, the oldest, was written (or counted lost): drop it from the queue."""
        with self._lock:
            if self._ops and self._ops[0] is op:
                self._ops.popleft()

    def lose(self, count: int, why: str) -> None:
        with self._lock:
            self.lost += count
        log.warning(why, extra={"extra_fields": {"count": count}})

    def clear(self) -> list[WriteOp]:
        with self._lock:
            ops = list(self._ops)
            self._ops.clear()
            return ops


def journal_path(folder: Path) -> Path:
    return folder / JOURNAL_FILE


def write_journal(folder: Path, ops: list[WriteOp]) -> None:
    """Replace the journal with ``ops``, atomically; raises OSError."""
    from .audit_key import _sync_dir

    path = journal_path(folder)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=f".{JOURNAL_FILE}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.chmod(tmp, 0o600)
            f.writelines(to_json(op) + "\n" for op in ops)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _sync_dir(folder)


def read_journal(folder: Path) -> list[WriteOp] | None:
    """The journal's ops, oldest first; None when there is none.

    One that cannot be read is renamed ``audit.pending.jsonl.unreadable-<stamp>``
    (never deleted) and raises ValueError naming it.
    """
    path = journal_path(folder)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(_set_journal_aside(path, str(exc))) from exc
    try:
        return [from_json(line) for line in text.splitlines() if line.strip()]
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise ValueError(_set_journal_aside(path, str(exc))) from exc


def _set_journal_aside(path: Path, error: str) -> str:
    kept = path.with_name(f"{path.name}.unreadable-{stamp()}")
    try:
        os.replace(path, kept)
    except OSError:
        return f"{path.name} could not be read ({error}) nor moved aside"
    return f"{path.name} could not be read ({error}); it was kept as {kept.name}"


def waiting_in_journal(folder: Path) -> int:
    """How many ops wait in the journal; for Doctor, which never replays it."""
    try:
        text = journal_path(folder).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return 0
    return sum(1 for line in text.splitlines() if line.strip())


def remove_journal(folder: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(journal_path(folder))
