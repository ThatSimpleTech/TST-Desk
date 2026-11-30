"""Key store outage windows (TD-5420, rule C).

A run that cannot use its key store (the keychain locked, timed out,
failing, or with no secret service running; or ``audit.key`` that cannot
be read or made) records its rows unsigned. Such rows are not shown to be
changed, only not verified, and only when they are rows an outage wrote; an
unsigned row anywhere else is a break (:mod:`tstd.audit_integrity`), since
nulling a MAC and rehashing needs no key.

A window is bound to row positions, not to the rows' times (review round 3,
finding 3: a row's ``ts`` is as easy to edit as its MAC). The windows are
lines in ``audit.key-store-outages`` in the data folder, 0600, only ever
appended to, times in full precision (``repr``):

- ``start <time> <tops> <marks>``: written by the first run of an outage
  before it writes its first row. ``tops`` is each table with a genesis and
  its newest rowid then (``turns=17,…``, ``-`` for none): the outage's rows
  come after. ``marks`` tells which audit.db that was (each table's first
  chained row hash, 16 hex; :class:`tstd.audit_log_now.LogNow`). The time is
  when that run started (:data:`RUN_STARTED`), for display. Later runs of the
  same outage leave it open, unless audit.db is another file now (set aside
  and started again): they then write a new ``start`` for it.
- ``window <start> <end> <spans> <marks> <key id> <mac>``: written by the
  first run that can sign again, before its first row. ``spans`` is, per
  table, the rowids the outage wrote (``turns=17:21``: rows 18 to 21), from
  the start's top to the newest rowid then; a low end of -1 also takes in a
  genesis made in the outage (the table had none at its start). ``marks`` is
  the file's then: a window covers rows only in that audit.db. The MAC is
  HMAC-SHA256 over the times, spans and marks with the key that run signs
  with, so a window is trusted only when a key the verifying run trusts
  signed it: a forged or edited line vouches for nothing.

When that key is the keychain's, each table's low end is first raised to its
newest rowid when a run last read this folder's key from the keychain
(``audit-key-store-seen-<folder id>``, written by every such run with the
tops and marks then), and the start time to that time: a start someone
edited cannot reach back over rows a keychain run signed before then.

A file is the same audit.db when any table's recorded first row hash still
matches. Only a log rewritten from the first row of every table reads as
another file.

Once the keychain holds the key, a window the folder key signed is never
trusted (review round 3, finding 4); the log the folder key signed was set
aside when the key moved (:mod:`tstd.audit_folder_switch`), and a window
recorded on it covers nothing in the new audit.db.

Review round 4: a line that does not parse (a rowid of 5000 digits, a field
that is not one TST Desk writes) is ignored, never raised: recording and
verifying go on, and Doctor names that such lines were ignored, once. Ignoring
a line can only take a window away, so it can never make a break pass.

What cannot be prevented: during an outage nothing outside the data folder
can be read, so the run in it trusts every window the file holds, and a
data-folder writer can make a break read "not verified" until a run reads
the keychain again. Rows a keychain run wrote after it last recorded that it
read the keychain (its start, or its last chain check) can be stripped of
their signatures and covered by a forged open window before the next run
starts. A whole audit.db made up between runs (every table rewritten from
its first row, unsigned) with a forged open outage reads as another file, so
the last keychain read does not bound it, and the next keychain run closes a
window over it: not verified, never verified; like deleting the file, which
the chain never claimed to detect. The file can be deleted: rows it covered
are then breaks, which is loud, not hidden.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .audit_files import sync_dir
from .audit_hash import HEX16, HEX64, mac_matches, sign
from .audit_key import (
    Answer,
    IntegrityKey,
    KeyRing,
    Resolved,
    keychain_get,
    keychain_put,
    seen_account,
)
from .audit_log_now import LogNow
from .audit_schema import DATA_COLUMNS
from .logging import get_logger

log = get_logger("tstd.audit_key_store")

OUTAGES_FILE = "audit.key-store-outages"
#: When this run started: the earliest time a row of it can carry.
RUN_STARTED = time.time()
#: The keychain answers after which this run could not use it.
_NOT_USABLE: frozenset[Answer] = frozenset({"locked", "no_service", "error"})
_APPEND = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
# A rowid is at most 19 digits (SQLite's is a signed 64-bit integer): a
# longer run is not one TST Desk wrote, and int() refuses past 4300 digits.
_TOP = re.compile(r"([a-z_]+)=(\d{1,19})")
_SPAN = re.compile(r"([a-z_]+)=(-1|\d{1,19}):(\d{1,19})")
_MARK = re.compile(r"([a-z_]+)=([0-9a-f]{16})")
#: Per table: rows with ``low < rowid <= high`` (no high: still open); a low of
#: -1 also takes in the table's genesis.
Span = tuple[str, int, int | None]


@dataclass(frozen=True)
class Window:
    """One outage: ``end`` None while it lasts (this run is in it)."""

    start: float
    end: float | None
    spans: tuple[Span, ...]

    def covers(self, table: str, rowid: int | None) -> bool:
        """Whether this outage wrote ``table``'s row ``rowid`` (None: its genesis)."""
        for name, low, high in self.spans:
            if name == table:
                if rowid is None:
                    return low < 0
                return low < rowid and (high is None or rowid <= high)
        return False


@dataclass(frozen=True)
class _Line:
    kind: str
    start: float
    raw: str
    tops: Mapping[str, int]
    marks: Mapping[str, str]
    end: float = 0.0
    #: The spans and marks as written: what the MAC covers.
    signed: str = ""
    key_id: str = ""
    mac: str = ""


def store_unavailable(found: Resolved) -> bool:
    """Whether the key store could not be used when ``found`` was resolved."""
    return found.key is None or found.keychain_answer in _NOT_USABLE


def _message(start: float, end: float, signed: str) -> str:
    return f"audit outage {start!r} {end!r} {signed}"


def _time(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if value == value and abs(value) != float("inf") else None


def tops_text(tops: Mapping[str, int]) -> str:
    return ",".join(f"{t}={n}" for t, n in sorted(tops.items())) or "-"


def _tops(text: str) -> dict[str, int] | None:
    if text == "-":
        return {}
    found = [_TOP.fullmatch(part) for part in text.split(",")]
    if not all(found):
        return None
    return {m.group(1): int(m.group(2)) for m in found if m is not None}


def marks_text(marks: Mapping[str, str]) -> str:
    return ",".join(f"{t}={h}" for t, h in sorted(marks.items())) or "-"


def _marks(text: str) -> dict[str, str] | None:
    if text == "-":
        return {}
    found = [_MARK.fullmatch(part) for part in text.split(",")]
    if not all(found):
        return None
    return {m.group(1): m.group(2) for m in found if m is not None}


def same_file(recorded: Mapping[str, str], now: LogNow) -> bool:
    """Whether marks recorded earlier are this audit.db's: any table's first row still matches."""
    return not recorded or any(now.marks.get(t) == h for t, h in recorded.items())


def _spans(text: str) -> tuple[Span, ...] | None:
    if text == "-":
        return ()
    found = [_SPAN.fullmatch(part) for part in text.split(",")]
    if not all(found):
        return None
    return tuple((m.group(1), int(m.group(2)), int(m.group(3))) for m in found if m is not None)


def _parse(raw: str) -> _Line | None:
    parts = raw.split(" ")
    start = _time(parts[1]) if len(parts) > 1 else None
    if start is None:
        return None
    if parts[0] == "start" and len(parts) == 4:
        tops, marks = _tops(parts[2]), _marks(parts[3])
        if tops is None or marks is None:
            return None
        return _Line("start", start, raw, tops, marks)
    if parts[0] == "window" and len(parts) == 7:
        end, marks = _time(parts[2]), _marks(parts[4])
        signature = HEX16.fullmatch(parts[5]) and HEX64.fullmatch(parts[6])
        if end is not None and marks is not None and signature and _spans(parts[3]) is not None:
            signed = f"{parts[3]} {parts[4]}"
            return _Line("window", start, raw, {}, marks, end, signed, parts[5], parts[6])
    return None


def _read(data_dir: Path) -> tuple[list[_Line], int]:
    """Every well-formed line, and how many others were passed over."""
    try:
        text = (data_dir / OUTAGES_FILE).read_bytes().decode("utf-8", "replace")
    except OSError:
        return [], 0
    found = [_parse(raw) for raw in text.splitlines() if raw]
    return [line for line in found if line is not None], sum(1 for x in found if x is None)


def _lines(data_dir: Path) -> list[_Line]:
    return _read(data_dir)[0]


def ignored_lines(data_dir: Path | None) -> int:
    """How many lines of the outages file do not parse, and so are ignored (round 4)."""
    return _read(data_dir)[1] if data_dir is not None else 0


def _open_start(lines: list[_Line]) -> _Line | None:
    """The outage still open: a ``start`` after the last ``window``."""
    found: _Line | None = None
    for line in lines:
        found = line if line.kind == "start" else None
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


def open_window(data_dir: Path, now: LogNow) -> float:
    """Record that an outage began, unless one is open on this audit.db. Its start; never raises.

    ``now`` is read before this run's first row.
    """
    begun = _open_start(_lines(data_dir))
    if begun is not None and same_file(begun.marks, now):
        return begun.start
    _append(data_dir, f"start {RUN_STARTED!r} {tops_text(now.tops)} {marks_text(now.marks)}\n")
    return RUN_STARTED


def _read_seen(data_dir: Path, now: LogNow) -> tuple[float | None, Mapping[str, int]]:
    """When a run last read the key from the keychain, and the tops then if this is that file."""
    answer, value = keychain_get(seen_account(data_dir))
    parts = (value or "").split(" ")
    if answer != "found" or len(parts) != 4 or parts[0] != "seen":
        return None, {}
    marks = _marks(parts[3])
    tops = _tops(parts[2]) if marks is not None and same_file(marks, now) else None
    return _time(parts[1]), tops or {}


def note_seen(data_dir: Path, now: LogNow) -> None:
    """Record in the keychain that a run read this folder's key there now, with ``now``."""
    stamp = f"seen {time.time()!r} {tops_text(now.tops)} {marks_text(now.marks)}"
    keychain_put(seen_account(data_dir), stamp)


def close_window(data_dir: Path, key: IntegrityKey, opened: float, now: LogNow) -> None:
    """End the open outage, signed with ``key``, the key this run signs with.

    Called before this run's first row: the outage wrote the rows after its
    start's tops (on another file, or none: all of them) up to ``now.newest``.
    It ends at ``opened``, when this run opened the log. With a keychain key,
    each low end and the start are first raised to the last keychain read,
    which is then moved to ``now``.
    """
    from_keychain = key.source == "keychain"
    begun = _open_start(_lines(data_dir))
    if begun is not None:
        seen, seen_tops = _read_seen(data_dir, now) if from_keychain else (None, {})
        start = max(begun.start, seen) if seen is not None else begun.start
        end = max(opened, start)
        tops = begun.tops if same_file(begun.marks, now) else {}
        spans: list[str] = []
        for table in DATA_COLUMNS:
            low = max(tops.get(table, -1), seen_tops.get(table, -1))
            high = now.newest.get(table, 0)
            # A low of -1 takes in a genesis only one made in the outage: a
            # table with none yet and no rows (a new audit.db) gets no span.
            if high > max(low, 0) or (low < 0 and table in now.tops):
                spans.append(f"{table}={low}:{max(high, 0)}")
        signed = f"{','.join(spans) or '-'} {marks_text(now.marks)}"
        mac = sign(key, _message(start, end, signed))
        _append(data_dir, f"window {start!r} {end!r} {signed} {key.key_id} {mac}\n")
    if from_keychain:
        note_seen(data_dir, now)


def windows(data_dir: Path | None, ring: KeyRing, outage: bool, now: LogNow) -> tuple[Window, ...]:
    """The windows the verifying run trusts, on this audit.db (``now``).

    In an outage, every window in the file, the open one included: nothing
    else can be read to check them. Otherwise only closed windows signed
    with a key the run trusts (the keychain's; the file key when the data
    folder is the key store). A window recorded on another audit.db covers
    nothing here.
    """
    if data_dir is None:
        return ()
    lines = _lines(data_dir)
    found: list[Window] = []
    for line in lines:
        if line.kind != "window" or not same_file(line.marks, now):
            continue
        if outage or _trusted(line, ring):
            spans = _spans(line.signed.split(" ")[0]) or ()
            found.append(Window(line.start, line.end, spans))
    begun = _open_start(lines)
    if outage and begun is not None:
        tops = begun.tops if same_file(begun.marks, now) else {}
        found.append(
            Window(begun.start, None, tuple((t, tops.get(t, -1), None) for t in DATA_COLUMNS))
        )
    return tuple(found)


def _trusted(line: _Line, ring: KeyRing) -> bool:
    keys: list[IntegrityKey] = list(ring.keychain)
    if not ring.keychain and ring.file is not None:
        keys.append(ring.file)
    message = _message(line.start, line.end, line.signed)
    return any(k.key_id == line.key_id and mac_matches(k, message, line.mac) for k in keys)
