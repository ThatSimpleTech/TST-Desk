"""Setting aside an audit database that is not the one TST Desk made (TD-5420, rounds 3-4).

When :mod:`tstd.audit_structure` finds that audit.db is not what this
build's migrations make, or SQLite cannot read it as a database at all,
the file is evidence, not a log to go on writing in: ``audit.db``,
``audit.db-wal`` and ``audit.db-shm`` are renamed to
``audit.db.tampered-<UTC stamp>`` (it opens as SQLite, with a different
structure), ``audit.db.damaged-<UTC stamp>`` (it does not) or
``audit.db.newer-<UTC stamp>`` (its schema version is one a newer TST Desk
made, which this build cannot check; TD-5421), with the
same ``-wal`` and ``-shm`` endings so SQLite still opens the copy with its
WAL, made 0600, and never deleted. A new audit.db is started at once.

That it happened is kept in ``audit.tampered.json`` (0600) in the data
folder, so Doctor names the file and what differed after every restart,
until the person deletes the note. Every kept file's name stays in it;
repeated "could not be moved" entries become one, with a count.

Review round 8: the note also says how many audit writes could not be
saved when TST Desk quit, and when (``lost_at_quit``: counts and a time,
no row data), so the next start's Doctor fails naming them.

``audit.db.folder-key-<UTC stamp>`` is the log the data-folder key signed,
set aside when the key moved to the OS keychain (:mod:`tstd.audit_folder_switch`).
It is not tampering: its note records the folder-key chain check made then,
and only a "broken at" result is a break (:attr:`TamperNote.breaks`).
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .audit_files import publish_private, read_side_file, side_kind
from .data_version import read_only
from .logging import get_logger
from .store_recovery import stamp

log = get_logger("tstd.audit_tamper")

NOTE_FILE = "audit.tampered.json"
_SIDES = ("-wal", "-shm")
#: ``unusable``: not a writable regular file at all (a directory, a FIFO); it
#: holds no spend, so it is not among the kept databases (review round 7).
Kind = Literal["tampered", "damaged", "newer", "unusable", "folder-key"]
#: Every kept audit database's name begins with one of these.
KEPT_PREFIXES = (
    "audit.db.tampered-",
    "audit.db.damaged-",
    "audit.db.newer-",
    "audit.db.folder-key-",
)
#: How the reason for the log the data-folder key signed begins; the check's
#: result follows after "; ".
FOLDER_KEY_WHY = (
    "the audit key moved from the data folder to the OS keychain, so the log at "
    "audit.db was set aside and a new log begun"
)
#: In a folder-key note, what the check found when it found a break.
FOLDER_KEY_BROKEN = ": broken at "
#: How the reason for a log a newer TST Desk wrote begins (TD-5421, review round 2).
NEWER_WHY = "written by a newer TST Desk"
#: How a note for a file that could not be moved begins.
UNMOVED = "audit.db, which could not be moved, so it was left in place"
UNREADABLE_NOTE = f"the note {NOTE_FILE} in the data folder could not be read"
#: Review round 5, defect 3: a FIFO, link or folder at the note's path.
IRREGULAR_NOTE = (
    f"the note {NOTE_FILE} in the data folder is not a regular file, so it was not read"
)
#: Past this the note is not read: it is a few hundred bytes per kept file.
MAX_NOTE_BYTES = 4 * 1024 * 1024
#: Why a kept file an earlier version left is in the note (review round 5).
EARLIER_WHY = (
    "an earlier version of TST Desk set it aside; it was found in the data folder "
    "when this version first started"
)
#: That the kept files an earlier version left were noted (review round 6). Its
#: own 0600 file, not the note (which the person deletes) nor data_version.json
#: (which is left as it is when unreadable, so every start looked like the first).
EARLIER_MARKER = "audit.earlier-noted"
# The note is read, changed and replaced whole: one writer at a time.
_NOTE_LOCK = threading.Lock()


def newer_why(version: int) -> str:
    """Why a log a newer TST Desk migrated was set aside: not changed, only not checkable."""
    return f"{NEWER_WHY} (schema v{version}); this version cannot check it"


@dataclass(frozen=True)
class TamperNote:
    """One audit.db set aside: its new name ("" when it could not be moved) and why.

    ``count`` is how many times a "could not be moved" entry happened; ``at``
    is then the last time.
    """

    kept_as: str
    why: str
    at: str
    count: int = 1

    @property
    def newer(self) -> bool:
        """It was set aside because a newer TST Desk wrote it, not because it was changed."""
        return self.why.startswith(NEWER_WHY) or self.why.startswith(f"{UNMOVED}: {NEWER_WHY}")

    @property
    def folder_key(self) -> bool:
        """It is the log the data-folder key signed, set aside when the key moved."""
        return bool(self.kept_as) and self.why.startswith(f"{FOLDER_KEY_WHY}; ")

    @property
    def result(self) -> str:
        """A folder-key note's check result ("verified with the folder key at ..."); else ""."""
        return self.why.removeprefix(f"{FOLDER_KEY_WHY}; ") if self.folder_key else ""

    @property
    def breaks(self) -> bool:
        """A real break: Doctor fails and the usage export refuses.

        A newer TST Desk's log is not (it fails Doctor in its own words), nor
        an honest switch's folder-key log, unless its check found a break.
        """
        if self.newer:
            return False
        return FOLDER_KEY_BROKEN in self.result if self.folder_key else True


def file_identity(path: Path) -> tuple[int, int] | None:
    """Which file is at ``path`` now (device, inode), or None if none is."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def unusable_path(path: Path) -> tuple[bool, str] | None:
    """Why ``path`` cannot be the audit log, and whether it is a regular file; None if it can.

    Nothing there (a new file is started) or a regular file this process can
    read and write is usable. Review round 7: a directory, a FIFO, or a 0400
    file at the path failed every write and every check.
    """
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return False, f"it could not be examined ({exc.strerror or type(exc).__name__})"
    if stat.S_ISDIR(st.st_mode):
        return False, "a directory was at the path, not a file"
    if not stat.S_ISREG(st.st_mode):
        return False, "something that is not a regular file (a FIFO, socket or device) was there"
    if not os.access(path, os.R_OK | os.W_OK):
        mode = stat.S_IMODE(st.st_mode)
        return True, f"it cannot be read and written (its permissions are {mode:04o})"
    return None


def kept_files(data_dir: Path) -> list[Path]:
    """Every audit database set aside in this folder, oldest stamp first (not -wal, -shm)."""
    found = [
        p
        for prefix in KEPT_PREFIXES
        for p in data_dir.glob(f"{prefix}*")
        if not p.name.endswith(_SIDES)
    ]
    return sorted(found, key=lambda p: (_stamp_of(p.name), p.name))


def _stamp_of(name: str) -> str:
    """The stamp in a kept file's name: what follows its prefix ("folder-key" has a dash)."""
    for prefix in KEPT_PREFIXES:
        if name.startswith(prefix):
            return name[len(prefix) :]
    return name


def _free_base(path: Path, kind: Kind) -> Path:
    name = f"{path.name}.{kind}-{stamp()}"
    base, n = path.with_name(name), 2
    while any(base.with_name(base.name + s).exists() for s in ("", *_SIDES)):
        base, n = path.with_name(f"{name}-{n}"), n + 1
    return base


def set_aside_kept(path: Path, kind: Kind) -> Path | None:
    """Rename ``path`` and its WAL files to ``<name>.<kind>-<stamp>``; the new path, or None.

    None when the folder belongs to a newer version (nothing is moved) or
    the database itself could not be renamed.
    """
    if read_only() is not None:
        return None
    base = _free_base(path, kind)
    try:
        os.replace(path, base)
    except OSError as exc:
        fields = {"path": str(path), "error": exc.strerror or type(exc).__name__}
        log.warning("could not set the changed audit log aside", extra={"extra_fields": fields})
        return None
    for side in _SIDES:
        try:
            os.replace(path.with_name(path.name + side), base.with_name(base.name + side))
        except FileNotFoundError:
            continue
        except OSError as exc:
            fields = {"path": str(path) + side, "error": exc.strerror or type(exc).__name__}
            log.warning("could not set an audit WAL file aside", extra={"extra_fields": fields})
    for name in ("", *_SIDES):
        kept = base.with_name(base.name + name)
        with contextlib.suppress(OSError):
            # A kept directory keeps its own contents reachable (review round 7).
            os.chmod(kept, 0o700 if kept.is_dir() else 0o600)
    what = "signed with the folder key" if kind == "folder-key" else "not the one TST Desk made"
    log.warning(f"audit log {what}; kept aside", extra={"extra_fields": {"path": str(base)}})
    return base


@dataclass(frozen=True)
class LostAtQuit:
    """Audit writes that could not be saved when TST Desk quit (review round 8).

    ``count`` at the last quit that lost any, at ``at``; ``earlier``: how
    many were lost at quits before it, since the note was last deleted.
    """

    count: int
    at: str
    earlier: int = 0


def _parse_lost(raw: object) -> LostAtQuit | None:
    item = raw.get("lost_at_quit") if isinstance(raw, dict) else None
    if not isinstance(item, dict):
        return None
    count, at, earlier = item.get("count"), item.get("at"), item.get("earlier", 0)
    counts = (count, earlier)
    if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in counts):
        return None
    if not isinstance(at, str) or not isinstance(count, int) or count < 1:
        return None
    return LostAtQuit(count, at, int(earlier))


def _read_raw(data_dir: Path) -> object:
    """The note's JSON; None when there is none, "" when it cannot be read.

    Read only as a regular file of at most :data:`MAX_NOTE_BYTES`, never
    waiting on it (review round 5, defect 3); anything else at its path is
    a note that cannot be read, so Doctor names it, and the next note
    written replaces it.
    """
    state, data = read_side_file(data_dir / NOTE_FILE, MAX_NOTE_BYTES)
    if state == "absent":
        return None
    if state != "ok":
        return ""
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        # RecursionError: a planted, deeply nested note (review round 7).
        return ""


def read_lost_at_quit(data_dir: Path) -> LostAtQuit | None:
    """The writes noted as lost at a quit (the latest that lost any), if any."""
    return _parse_lost(_read_raw(data_dir))


def record_lost_at_quit(data_dir: Path, count: int) -> None:
    """Note that ``count`` audit writes could not be saved at this quit. Never raises."""
    if count < 1:
        return
    with _NOTE_LOCK:
        before = read_lost_at_quit(data_dir)
        earlier = before.count + before.earlier if before is not None else 0
        lost = LostAtQuit(count, stamp(), earlier)
        if not _write_note(data_dir, _kept(read_notes(data_dir)), lost):
            # The folder cannot be written: the count reaches only this log line,
            # not the next Doctor (review round 9; the docs say so).
            log.warning(
                "audit writes lost at quit could not be noted for Doctor",
                extra={"extra_fields": {"lost": count}},
            )


def _kept(notes: tuple[TamperNote, ...]) -> list[TamperNote]:
    """``notes`` as they are written back: an unreadable note is kept, with a time."""
    at = stamp()
    return [n if n.at else TamperNote(n.kept_as, n.why, at) for n in notes]


def _parse(raw: object) -> tuple[TamperNote, ...] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("set_aside"), list):
        return None
    notes: list[TamperNote] = []
    for item in raw["set_aside"]:
        if not isinstance(item, dict):
            return None
        kept_as, why, at = (item.get(k) for k in ("kept_as", "why", "at"))
        count = item.get("count", 1)
        if not (isinstance(kept_as, str) and isinstance(why, str) and isinstance(at, str)):
            return None
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            return None
        # Text that is not UTF-8 (a planted lone surrogate) is made writable,
        # or writing the note back raised and Doctor's row failed (review round 8).
        notes.append(TamperNote(_clean(kept_as), _clean(why), _clean(at), count))
    return tuple(notes)


def _clean(text: str) -> str:
    return text.encode("utf-8", "replace").decode("utf-8")


def read_notes(data_dir: Path) -> tuple[TamperNote, ...]:
    """Every audit.db set aside in this folder; an unreadable note still counts as one."""
    raw = _read_raw(data_dir)
    if raw is None:
        return ()
    notes = _parse(raw)
    if notes is None:
        irregular = side_kind(data_dir / NOTE_FILE) == "not_regular"
        return (TamperNote("", IRREGULAR_NOTE if irregular else UNREADABLE_NOTE, ""),)
    return notes


def _merged(previous: tuple[TamperNote, ...], new: TamperNote) -> list[TamperNote]:
    """``previous`` plus ``new``: every kept name stays; a repeated unnamed entry is counted."""
    # An unreadable note is not dropped silently: that it was is kept.
    notes = _kept(previous)
    if new.kept_as:
        return [*notes, new]

    def group(note: TamperNote) -> tuple[str, bool]:
        # A "newer" entry never absorbs a tampered one, nor the reverse: the
        # latest reason would hide the other from Doctor (review round 3).
        return (UNMOVED if note.why.startswith(UNMOVED) else note.why), note.newer

    same = [n for n in notes if not n.kept_as and group(n) == group(new)]
    rest = [n for n in notes if n not in same]
    count = sum(n.count for n in same) + 1
    return [*rest, TamperNote("", new.why, new.at, count)]


def record_note(data_dir: Path, kept_as: str, why: str) -> None:
    """Add one set-aside to the note (0600, replaced whole, atomically). Never raises."""
    with _NOTE_LOCK:
        notes = _merged(read_notes(data_dir), TamperNote(kept_as, why, stamp()))
        _write_note(data_dir, notes, read_lost_at_quit(data_dir))


def note_earlier_kept(data_dir: Path) -> None:
    """Add each kept file the note does not name yet: an earlier version set it aside.

    Before this version an ``audit.db.damaged-*`` was kept with no note, so
    one that cannot be read paused every chat while Doctor named nothing
    (review round 5). Run on the first start after the upgrade, and only
    until :data:`EARLIER_MARKER` says it was done, so deleting the note
    keeps working (review round 6). Never raises.
    """
    marker = data_dir / EARLIER_MARKER
    if marker.exists() or marker.is_symlink():
        return
    with _NOTE_LOCK:
        notes = read_notes(data_dir)
        named = {n.kept_as for n in notes}
        found = [p.name for p in kept_files(data_dir) if p.name not in named]
        merged = list(notes)
        for name in found:
            merged = _merged(tuple(merged), TamperNote(name, EARLIER_WHY, stamp()))
        if found and not _write_note(data_dir, merged, read_lost_at_quit(data_dir)):
            return  # tried again on the next start
    try:
        publish_private(marker, stamp() + "\n")
    except OSError as exc:
        log.warning(
            "could not record that earlier kept audit files were noted",
            extra={"extra_fields": {"error": exc.strerror or type(exc).__name__}},
        )


def _write_note(data_dir: Path, notes: list[TamperNote], lost: LostAtQuit | None) -> bool:
    content: dict[str, object] = {"set_aside": [n.__dict__ for n in notes]}
    if lost is not None:
        content["lost_at_quit"] = lost.__dict__
    body = json.dumps(content, ensure_ascii=False, indent=1)
    try:
        fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=f".{NOTE_FILE}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(body + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, data_dir / NOTE_FILE)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
    except OSError as exc:
        log.warning(
            "could not write the audit note",
            extra={"extra_fields": {"error": exc.strerror or type(exc).__name__}},
        )
        return False
    return True
