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
  come after. ``marks`` tells which audit.db that was (16 hex naming each
  table's genesis row; :class:`tstd.audit_log_now.LogNow`). The time is
  when that run started (:data:`RUN_STARTED`), for display. Later runs of the
  same outage leave it open, unless audit.db is another file now (set aside
  and started again): they then write a new ``start`` for it.
- ``window <start> <end> <spans> <marks> <key id> <mac>``: written by the
  first run that can sign again, before its first row. ``spans`` is, per
  table, the rowids the outage wrote (``turns=17:21``: rows 18 to 21), from
  the start's top to the newest rowid then; a low end of -1 also takes in a
  genesis made in the outage (the table had none at its start); a table with
  no genesis yet gets no span. ``marks`` is the file's then, never ``-``: a
  window covers a table's rows only while that table's genesis is the one it
  recorded (review round 5, defect 2), and one closed before audit.db had a
  genesis is written once the run's chain begins (:class:`Closing`). The MAC is
  HMAC-SHA256 over the times, spans and marks with the key that run signs
  with, so a window is trusted only when a key the verifying run trusts
  signed it: a forged or edited line vouches for nothing.

When that key is the keychain's, each table's low end is first raised to its
newest rowid when a run last read this folder's key from the keychain
(``audit-key-store-seen-<folder id>``, written by every such run with the
tops and marks then), and the start time to that time: a start someone
edited cannot reach back over rows a keychain run signed before then.

For a ``start`` and a keychain read, a file is the same audit.db when any
table's recorded genesis still matches (no marks: the same file, which only
narrows a window). A window is held to its file table by table.

A genesis written in an outage is unsigned and covered by the window like
the outage's rows: the rows before the chain began then read "not verified",
which is accurate, since no key ever signed them; edited after the window
was written, that genesis no longer matches it, and they are a break.

The file is read only as a regular file of at most :data:`MAX_OUTAGES_BYTES`,
never waited on and never through a link, and appended to the same way
(:mod:`tstd.audit_files`, review round 5, defect 3).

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
starts. A whole audit.db made up between runs (every table's genesis
rewritten, unsigned) with a forged open outage reads as another file, so
the last keychain read does not bound it, and the next keychain run closes a
window over it: not verified, never verified; like deleting the file, which
the chain never claimed to detect. The file can be deleted: rows it covered
are then breaks, which is loud, not hidden.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .audit_files import SideState, append_side_file, read_side_file, sync_dir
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
from .audit_log_now import LogNow
from .audit_outage_lines import (
    Line,
    Span,
    marks_text,
    outage_message,
    parse_line,
    parse_marks,
    parse_spans,
    parse_time,
    parse_tops,
    tops_text,
)
from .audit_schema import DATA_COLUMNS
from .logging import get_logger

log = get_logger("tstd.audit_key_store")

OUTAGES_FILE = "audit.key-store-outages"
#: When this run started: the earliest time a row of it can carry.
RUN_STARTED = time.time()
#: The keychain answers after which this run could not use it.
_NOT_USABLE: frozenset[Answer] = frozenset({"locked", "no_service", "error"})
#: The file is lines of a few hundred bytes; past this it is not read (round 5).
MAX_OUTAGES_BYTES = 4 * 1024 * 1024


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


def store_unavailable(found: Resolved) -> bool:
    """Whether the key store could not be used when ``found`` was resolved."""
    return found.key is None or found.keychain_answer in _NOT_USABLE


def same_file(recorded: Mapping[str, str], now: LogNow) -> bool:
    """Whether a start or a keychain read was recorded on this audit.db: any genesis still matches.

    A record with no marks (made before the chain began) counts as this file:
    it only raises a window's low ends, never widens one. A window is held
    to its own file table by table (:func:`windows`), never by this.
    """
    return not recorded or any(now.marks.get(t) == h for t, h in recorded.items())


def folder_window_here(data_dir: Path, key_id: str, now: LogNow) -> bool:
    """Whether the folder key signed a window recorded on this audit.db (review round 8).

    A data_folder log that only Doctor or an export ever touched holds no
    signed row, but its window says the folder key was its key: the switch
    must still run. Held to this file by its genesis marks, so the new log
    after a switch never matches the old windows.
    """
    return any(
        line.key_id == key_id
        and line.marks
        and any(now.marks.get(t) == h for t, h in line.marks.items())
        for line in _lines(data_dir)
    )


def _read(data_dir: Path) -> tuple[list[Line], int]:
    """Every well-formed line, and how many others were passed over.

    Read only as a regular file of at most :data:`MAX_OUTAGES_BYTES`, never
    waiting on it (review round 5, defect 3): anything else holds no window.
    """
    state, data = read_side_file(data_dir / OUTAGES_FILE, MAX_OUTAGES_BYTES)
    if state != "ok":
        return [], 0
    found = [parse_line(raw) for raw in data.decode("utf-8", "replace").splitlines() if raw]
    return [line for line in found if line is not None], sum(1 for x in found if x is None)


def _lines(data_dir: Path) -> list[Line]:
    return _read(data_dir)[0]


def outages_file_state(data_dir: Path) -> SideState:
    """What is at the outages file's path; "not_regular" or "too_large": it is ignored."""
    return read_side_file(data_dir / OUTAGES_FILE, MAX_OUTAGES_BYTES)[0]


def ignored_lines(data_dir: Path | None) -> int:
    """How many lines of the outages file do not parse, and so are ignored (round 4)."""
    return _read(data_dir)[1] if data_dir is not None else 0


def _open_start(lines: list[Line]) -> Line | None:
    """The outage still open: a ``start`` after the last ``window``."""
    found: Line | None = None
    for line in lines:
        found = line if line.kind == "start" else None
    return found


def _append(data_dir: Path, text: str) -> bool:
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        append_side_file(data_dir / OUTAGES_FILE, text)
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
    marks = parse_marks(parts[3])
    tops = parse_tops(parts[2]) if marks is not None and same_file(marks, now) else None
    return parse_time(parts[1]), tops or {}


def note_seen(data_dir: Path, now: LogNow) -> None:
    """Record in the keychain that a run read this folder's key there now, with ``now``."""
    stamp = f"seen {time.time()!r} {tops_text(now.tops)} {marks_text(now.marks)}"
    keychain_put(seen_account(data_dir), stamp)


@dataclass(frozen=True)
class Closing:
    """An outage window this run closes, its spans read before its first row (round 5).

    Written once audit.db has a mark for every table it spans (a genesis):
    a window is never written without the file it covers.
    """

    key: IntegrityKey
    start: float
    end: float
    spans: tuple[Span, ...]

    @property
    def window(self) -> Window:
        """The window as this run trusts it before it is written: it read the spans itself."""
        return Window(self.start, self.end, self.spans)


def _spans_text(spans: tuple[Span, ...]) -> str:
    return ",".join(f"{t}={low}:{high}" for t, low, high in spans) or "-"


def _plan_close(data_dir: Path, key: IntegrityKey, opened: float, now: LogNow) -> Closing | None:
    begun = _open_start(_lines(data_dir))
    if begun is None:
        return None
    from_keychain = key.source == "keychain"
    seen, seen_tops = _read_seen(data_dir, now) if from_keychain else (None, {})
    start = max(begun.start, seen) if seen is not None else begun.start
    tops = begun.tops if same_file(begun.marks, now) else {}
    spans: list[Span] = []
    for table in DATA_COLUMNS:
        if table not in now.tops:
            # No genesis yet: its rows are not chained, and the genesis made
            # next covers them by its digest. Nothing for a window to cover.
            continue
        low = max(tops.get(table, -1), seen_tops.get(table, -1))
        high = now.newest.get(table, 0)
        # A low of -1 takes in a genesis made in the outage (none at its start).
        if high > max(low, 0) or low < 0:
            spans.append((table, low, max(high, 0)))
    return Closing(key, start, max(opened, start), tuple(spans))


def finish_close(data_dir: Path, closing: Closing, now: LogNow) -> bool:
    """Write ``closing``, bound to ``now``'s marks; False, nothing written, while one is unknown.

    Never written with marks ``-`` (review round 5, defect 2): a table it
    spans with no genesis yet waits for the genesis this run makes.
    """
    if not now.marks or any(t not in now.marks for t, _, _ in closing.spans):
        return False
    signed = f"{_spans_text(closing.spans)} {marks_text(now.marks)}"
    mac = sign(closing.key, outage_message(closing.start, closing.end, signed))
    line = f"window {closing.start!r} {closing.end!r} {signed} {closing.key.key_id} {mac}\n"
    _append(data_dir, line)
    return True


def close_window(data_dir: Path, key: IntegrityKey, opened: float, now: LogNow) -> Closing | None:
    """End the open outage, signed with ``key``, the key this run signs with.

    Called before this run's first row: the outage wrote the rows after its
    start's tops (on another file, or none: all of them) up to ``now.newest``,
    in the tables with a genesis. It ends at ``opened``, when this run opened
    the log. With a keychain key, each low end and the start are first
    raised to the last keychain read, which is then moved to ``now``.

    Returns the window still to write when audit.db has no genesis to bind
    it to yet (:func:`finish_close`, once the chain began), else None.
    """
    closing = _plan_close(data_dir, key, opened, now)
    if closing is not None and finish_close(data_dir, closing, now):
        closing = None
    if key.source == "keychain":
        note_seen(data_dir, now)
    return closing


def windows(data_dir: Path | None, ring: KeyRing, outage: bool, now: LogNow) -> tuple[Window, ...]:
    """The windows the verifying run trusts, on this audit.db (``now``).

    In an outage, every window in the file, the open one included: nothing
    else can be read to check them. Otherwise only closed windows signed
    with a key the run trusts (the keychain's; the file key when the data
    folder is the key store). A window covers a table's rows only while
    that table's genesis is the one it recorded (review round 5, defect 2):
    on another audit.db, or after that genesis was edited, it covers nothing.
    """
    if data_dir is None:
        return ()
    lines = _lines(data_dir)
    found: list[Window] = []
    for line in lines:
        if line.kind != "window" or not (outage or _trusted(line, ring)):
            continue
        spans = parse_spans(line.signed.split(" ")[0]) or ()
        bound = tuple(
            span
            for span in spans
            if span[0] in line.marks and now.marks.get(span[0]) == line.marks[span[0]]
        )
        if bound:
            found.append(Window(line.start, line.end, bound))
    begun = _open_start(lines)
    if outage and begun is not None:
        tops = begun.tops if same_file(begun.marks, now) else {}
        found.append(
            Window(begun.start, None, tuple((t, tops.get(t, -1), None) for t in DATA_COLUMNS))
        )
    return tuple(found)


def _trusted(line: Line, ring: KeyRing) -> bool:
    keys: list[IntegrityKey] = list(ring.keychain)
    if not ring.keychain and ring.file is not None and ring.file_trusted:
        keys.append(ring.file)
    message = outage_message(line.start, line.end, line.signed)
    return any(k.key_id == line.key_id and mac_matches(k, message, line.mac) for k in keys)
