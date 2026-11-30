"""Key store outage windows (TD-5420, rule C).

A run that cannot use its key store (the keychain locked, timed out,
failing, or with no secret service running; or ``audit.key`` that cannot
be read or made) records its rows unsigned. Such rows are not shown to be
changed, only not verified, and only when they fall inside a recorded
outage window; an unsigned row outside every window is a break
(:mod:`tstd.audit_integrity`), since nulling a MAC and rehashing needs no key.

The windows are lines in ``audit.key-store-outages`` in the data folder,
0600, only ever appended to, every time in full precision (``repr``):

- ``start <time>``: written by the first run of an outage before it writes
  its first row. The time is when that run started (:data:`RUN_STARTED`),
  so a row it stamped before it found the key store unavailable is inside.
  Later runs of the same outage leave it open.
- ``window <start> <end> <key id> <mac>``: written by the first run that can
  sign again, ``end`` being when it opened the log. The MAC is HMAC-SHA256 with
  the key that run signs with, so a window is trusted only when a key the
  verifying run trusts signed it: a forged or edited line vouches for nothing.

When that key is the keychain's, ``start`` is first raised to the last time
a run read this folder's key from the keychain (``audit-key-store-seen-<folder
id>``, written by every such run): a start someone moved earlier cannot
reach back over rows a keychain run signed before that time.

What cannot be prevented: during an outage nothing outside the data folder
can be read, so the run in it trusts every window the file holds, and a
data-folder writer can make a break read "not verified" until a run reads
the keychain again. Rows a keychain run wrote after it last recorded that it
read the keychain (its start, or its last chain check) can be stripped of
their signatures and covered by a forged open window before the next run
starts. The file can be deleted: rows it covered are then breaks, which is
loud, not hidden.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path

from .audit_files import sync_dir
from .audit_hash import mac_matches, sign
from .audit_key import (
    Answer,
    IntegrityKey,
    KeyRing,
    Resolved,
    keychain_get,
    keychain_put,
    seen_account,
)
from .logging import get_logger

log = get_logger("tstd.audit_key_store")

OUTAGES_FILE = "audit.key-store-outages"
#: When this run started: the earliest time a row of it can carry.
RUN_STARTED = time.time()
#: The keychain answers after which this run could not use it.
_NOT_USABLE: frozenset[Answer] = frozenset({"locked", "no_service", "error"})
_APPEND = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)


@dataclass(frozen=True)
class Window:
    """One outage: ``end`` None while it lasts (this run is in it)."""

    start: float
    end: float | None

    def covers(self, when: float) -> bool:
        return self.start <= when and (self.end is None or when <= self.end)


@dataclass(frozen=True)
class _Line:
    kind: str
    start: float
    end: float = 0.0
    key_id: str = ""
    mac: str = ""


def store_unavailable(found: Resolved) -> bool:
    """Whether the key store could not be used when ``found`` was resolved."""
    return found.key is None or found.keychain_answer in _NOT_USABLE


def _message(start: float, end: float) -> str:
    return f"audit outage {start!r} {end!r}"


def _time(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if value == value and abs(value) != float("inf") else None


def _lines(data_dir: Path) -> list[_Line]:
    """Every well-formed line; anything else is passed over."""
    try:
        text = (data_dir / OUTAGES_FILE).read_bytes().decode("utf-8", "replace")
    except OSError:
        return []
    out: list[_Line] = []
    for raw in text.splitlines():
        parts = raw.split(" ")
        start = _time(parts[1]) if len(parts) > 1 else None
        if start is None:
            continue
        if parts[0] == "start" and len(parts) == 2:
            out.append(_Line("start", start))
        elif parts[0] == "window" and len(parts) == 5:
            end = _time(parts[2])
            if end is not None:
                out.append(_Line("window", start, end, parts[3], parts[4]))
    return out


def _open_start(lines: list[_Line]) -> float | None:
    """The start of the outage still open: a ``start`` after the last ``window``."""
    found: float | None = None
    for line in lines:
        found = line.start if line.kind == "start" else None
    return found


def _append(data_dir: Path, text: str) -> bool:
    path = data_dir / OUTAGES_FILE
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, _APPEND, 0o600)
        try:
            os.write(fd, text.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        log.warning(
            "the audit key store outage could not be recorded; its rows will read as changed",
            extra={"extra_fields": {"error": exc.strerror or type(exc).__name__}},
        )
        return False
    sync_dir(data_dir)
    return True


def open_window(data_dir: Path) -> float:
    """Record that an outage began, unless one is open. Its start; never raises."""
    begun = _open_start(_lines(data_dir))
    if begun is not None:
        return begun
    _append(data_dir, f"start {RUN_STARTED!r}\n")
    return RUN_STARTED


def _read_seen(data_dir: Path) -> float | None:
    answer, value = keychain_get(seen_account(data_dir))
    word, _, stamp = (value or "").partition(" ")
    return _time(stamp) if answer == "found" and word == "seen" else None


def note_seen(data_dir: Path) -> None:
    """Record in the keychain that a run read this folder's key there now."""
    keychain_put(seen_account(data_dir), f"seen {time.time()!r}")


def close_window(data_dir: Path, key: IntegrityKey, opened: float) -> None:
    """End the open outage, signed with ``key``, the key this run signs with.

    It ends at ``opened``, when this run opened the log: the rows it stamps
    after are signed, and none of them falls inside. With a keychain key,
    the start is first raised to the last time a run read the keychain, and
    that time is then moved to now.
    """
    from_keychain = key.source == "keychain"
    start = _open_start(_lines(data_dir))
    if start is not None:
        seen = _read_seen(data_dir) if from_keychain else None
        start = max(start, seen) if seen is not None else start
        end = max(opened, start)
        mac = sign(key, _message(start, end))
        _append(data_dir, f"window {start!r} {end!r} {key.key_id} {mac}\n")
    if from_keychain:
        note_seen(data_dir)


def windows(data_dir: Path | None, ring: KeyRing, outage: bool) -> tuple[Window, ...]:
    """The windows the verifying run trusts.

    In an outage, every window in the file, the open one included: nothing
    else can be read to check them. Otherwise only closed windows signed
    with a key the run trusts: the keychain's; the folder key kept at the
    switch, for a window that ended by then; the file key when the data
    folder is the key store.
    """
    if data_dir is None:
        return ()
    lines = _lines(data_dir)
    found: list[Window] = []
    for line in lines:
        if line.kind != "window":
            continue
        if outage or _trusted(line, ring):
            found.append(Window(line.start, line.end))
    begun = _open_start(lines)
    if outage and begun is not None:
        found.append(Window(begun, None))
    return tuple(found)


def _trusted(line: _Line, ring: KeyRing) -> bool:
    keys: list[IntegrityKey] = list(ring.keychain)
    if ring.kept is not None and line.end <= ring.kept.at:
        keys.append(ring.kept.key)
    if not ring.keychain and ring.file is not None:
        keys.append(ring.file)
    message = _message(line.start, line.end)
    return any(k.key_id == line.key_id and mac_matches(k, message, line.mac) for k in keys)
