"""Setting aside an audit database whose structure was changed (TD-5420, review round 3).

When :mod:`tstd.audit_structure` finds that audit.db is not what this
build's migrations make, the file is evidence, not a log to go on writing
in: ``audit.db``, ``audit.db-wal`` and ``audit.db-shm`` are renamed to
``audit.db.tampered-<UTC stamp>`` (with the same ``-wal`` and ``-shm``
endings, so SQLite still opens the copy with its WAL), made 0600, and
never deleted. A new audit.db is started at once.

That it happened is kept in ``audit.tampered.json`` (0600) in the data
folder, so Doctor names the file and what differed after every restart,
until the person deletes the note.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .data_version import read_only
from .logging import get_logger
from .store_recovery import stamp

log = get_logger("tstd.audit_tamper")

NOTE_FILE = "audit.tampered.json"
_SIDES = ("-wal", "-shm")
#: Only the newest notes are kept, so the file stays small.
_MAX_NOTES = 20


@dataclass(frozen=True)
class TamperNote:
    """One audit.db set aside: its new name ("" when it could not be moved) and why."""

    kept_as: str
    why: str
    at: str


def file_identity(path: Path) -> tuple[int, int] | None:
    """Which file is at ``path`` now (device, inode), or None if none is."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _free_base(path: Path) -> Path:
    name = f"{path.name}.tampered-{stamp()}"
    base, n = path.with_name(name), 2
    while any(base.with_name(base.name + s).exists() for s in ("", *_SIDES)):
        base, n = path.with_name(f"{name}-{n}"), n + 1
    return base


def set_aside_tampered(path: Path) -> Path | None:
    """Rename ``path`` and its WAL files to ``<name>.tampered-<stamp>``; the new path, or None.

    None when the folder belongs to a newer version (nothing is moved) or
    the database itself could not be renamed.
    """
    if read_only() is not None:
        return None
    base = _free_base(path)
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
        with contextlib.suppress(OSError):
            os.chmod(base.with_name(base.name + name), 0o600)
    log.warning(
        "audit log structure changed; kept aside", extra={"extra_fields": {"path": str(base)}}
    )
    return base


def _parse(raw: object) -> tuple[TamperNote, ...] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("set_aside"), list):
        return None
    notes: list[TamperNote] = []
    for item in raw["set_aside"]:
        if not isinstance(item, dict):
            return None
        fields = [item.get(k) for k in ("kept_as", "why", "at")]
        if not all(isinstance(f, str) for f in fields):
            return None
        notes.append(TamperNote(*(str(f) for f in fields)))
    return tuple(notes)


def read_notes(data_dir: Path) -> tuple[TamperNote, ...]:
    """Every audit.db set aside in this folder; an unreadable note still counts as one."""
    path = data_dir / NOTE_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ()
    except (OSError, UnicodeDecodeError):
        text = ""
    try:
        notes = _parse(json.loads(text))
    except ValueError:
        notes = None
    if notes is None:
        return (TamperNote("", f"the note {NOTE_FILE} in the data folder could not be read", ""),)
    return notes


def record_note(data_dir: Path, kept_as: str, why: str) -> None:
    """Add one set-aside to the note (0600, replaced whole). Never raises."""
    previous = [n for n in read_notes(data_dir) if n.at]
    notes = [*previous, TamperNote(kept_as, why, stamp())][-_MAX_NOTES:]
    body = json.dumps({"set_aside": [n.__dict__ for n in notes]}, ensure_ascii=False, indent=1)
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
            "could not record that the audit log was set aside",
            extra={"extra_fields": {"error": exc.strerror or type(exc).__name__}},
        )
