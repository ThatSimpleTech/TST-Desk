"""When a store file cannot be read, keep it and recover what can be (ERR2B-04).

sessions.json and scheduler/jobs.json were each read whole and believed: one
truncation or bad byte and the app started with no chats or no schedules,
said nothing, and the next save overwrote the file for good. Now:

- the unreadable file is moved to ``<name>.damaged-<UTC stamp>`` and never
  written again;
- every save first keeps the file it replaces as ``<name>.bak``, which a
  failed load falls back to;
- the chat list is rebuilt from the session folders it does not name
  (``sessions/<id>/``), as far as their own files say where they belong, and
  one that is gone is recovered the same way (TD-5568);
- what happened is kept as a ``Recovery`` for the daemon to tell the windows;
- a small file, such as the stars or a switch, is kept aside the same way and
  starts anew (``keep_damaged``, TD-5569).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .data_version import read_only
from .logging import get_logger

log = get_logger("tstd.store_recovery")


@dataclass(frozen=True)
class Recovery:
    """One store that could not be read, and what came back."""

    store: str  # "sessions", "jobs", "audit" or a small file's (``keep_damaged``)
    kept_as: str  # the damaged file's new name, beside the store; "" when it was gone
    from_backup: int  # rows read back from <name>.bak
    rebuilt: int  # session rows rebuilt from their folders
    error: str
    #: The store could not be opened at all; this run keeps it in memory (ERR2B-06).
    memory_only: bool = False


#: The temp files of a save of config.yaml, the stars or the deletions under way,
#: as ``mkstemp`` names them.
_UNFINISHED = re.compile(r"(?:config\.yaml|\.session_stars\.|\.deleting\.json\.)[a-z0-9_]{8}\.tmp")
_UNFINISHED_AGE_S = 24 * 60 * 60


def drop_unfinished(data_dir: Path) -> None:
    """Delete what a hard stop left of saving the settings or the stars (TD-5579).

    The save never landed, and the file it was for is whole. Older than a day: the
    command line saves the settings too, and may be doing so now.
    """
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return
    with contextlib.suppress(OSError):
        for left in list(data_dir.glob("*.tmp")):
            if not _UNFINISHED.fullmatch(left.name):
                continue
            with contextlib.suppress(OSError):
                if time.time() - left.stat().st_mtime > _UNFINISHED_AGE_S:
                    left.unlink()


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def backup_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.bak")


def keep_backup(path: Path) -> None:
    """Before a save replaces *path*, keep it as ``<name>.bak`` (owner-only)."""
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return
    if not path.exists():
        return
    bak = backup_path(path)
    tmp = bak.with_name(f".{bak.name}.tmp")
    try:
        # Closed to others before anything is in it: a stop in between leaves it there.
        tmp.unlink(missing_ok=True)
        os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        shutil.copyfile(path, tmp)
        os.replace(tmp, bak)
    except OSError as e:
        with contextlib.suppress(OSError):
            tmp.unlink()
        fields = {"path": str(path), "error": str(e)}
        log.warning("could not keep a backup", extra={"extra_fields": fields})


def set_aside(path: Path) -> Path | None:
    """Move an unreadable *path* to ``<name>.damaged-<stamp>``; the new path, or None."""
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return None
    target = _free_name(path, f"{path.name}.damaged-{stamp()}")
    try:
        os.replace(path, target)
        os.chmod(target, 0o600)
    except OSError as e:
        fields = {"path": str(path), "error": str(e)}
        log.warning("could not set the damaged file aside", extra={"extra_fields": fields})
        return None
    log.warning("store file unreadable; kept aside", extra={"extra_fields": {"path": str(target)}})
    return target


#: The small files this process found unreadable: where each is now, and what is told.
_KEPT: list[tuple[Path, Recovery]] = []


def keep_damaged(path: Path, store: str, error: object = "not what this version writes") -> None:
    """Keep a small file that cannot be read, before anything is written in its place (TD-5569).

    It reads as empty, or as the default, so the next save would have ended
    what stood in it. In a newer version's folder it stays where it is, and
    nothing is written over it there.
    """
    note_kept(set_aside(path) or path, store, error)


def note_kept(kept: Path, store: str, error: object = "") -> None:
    """A damaged file is kept as *kept*: the windows are told of it."""
    if not any(known == kept for known, _ in _KEPT):
        _KEPT.append((kept, Recovery(store, kept.name, from_backup=0, rebuilt=0, error=str(error))))


def kept_count() -> int:
    """How many small files this process has kept so far."""
    return len(_KEPT)


def kept_files(data_dir: Path, workspaces: Iterable[str], since: int = 0) -> list[Recovery]:
    """The small files kept in *data_dir* and *workspaces* that are still there.

    One in the data folder is named from there, one in a project by its whole
    path. With *since*, a ``kept_count`` from before, only the ones after it.
    """
    homes = [Path(w) for w in workspaces]
    found = []
    for kept, row in _KEPT[since:]:
        if not kept.exists():
            continue
        if kept.is_relative_to(data_dir):
            found.append(replace(row, kept_as=kept.relative_to(data_dir).as_posix()))
        elif any(kept.is_relative_to(home) for home in homes):
            found.append(replace(row, kept_as=str(kept)))
    return found


#: What no window has been told yet (TD-5574): a daemon that ran without one took it along.
UNTOLD_FILE = "recoveries.json"


def load_untold(data_dir: Path) -> list[Recovery]:
    """The recoveries of earlier runs that no window came to hear of."""
    try:
        raw = json.loads((data_dir / UNTOLD_FILE).read_text(encoding="utf-8"))
        rows = [Recovery(**row) for row in raw]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, TypeError) as e:
        log.warning(
            "the untold recoveries are unreadable", extra={"extra_fields": {"error": str(e)}}
        )
        return []
    # One whose kept file was deleted since is seen to, as in ``kept_files``.
    return [row for row in rows if not row.kept_as or (data_dir / row.kept_as).exists()]


def keep_untold(data_dir: Path, rows: Iterable[Recovery]) -> None:
    """Keep *rows* for the first window, also one of a later run; without any, no file."""
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return
    # What a run keeps in memory only is no news to the next one.
    kept = [asdict(row) for row in rows if not row.memory_only]
    path = data_dir / UNTOLD_FILE
    try:
        if not kept:
            path.unlink(missing_ok=True)
            return
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(json.dumps(kept), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as e:
        log.warning("could not keep the recoveries", extra={"extra_fields": {"error": str(e)}})


def _free_name(path: Path, name: str) -> Path:
    """*name* beside *path*, or ``name-2``, ``name-3``… when it is taken.

    The stamp is to the second; a second damage in the same second used to
    replace the first copy (the audit of ERR2B-04).
    """
    target = path.with_name(name)
    n = 2
    while target.exists():
        target = path.with_name(f"{name}-{n}")
        n += 1
    return target


def read_backup(path: Path) -> Any | None:
    """The parsed ``<name>.bak`` of *path*, or None when it is missing or unreadable."""
    bak = backup_path(path)
    try:
        return json.loads(bak.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ── Rebuilding the chat list from the session folders ────────────────────


def _first_user_text(conversation: Any) -> str:
    if not isinstance(conversation, list):
        return ""
    for message in conversation:
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def _workspace_from(conversation: Any) -> str | None:
    """The ``Workspace root:`` line the system prompt carries (TD-1810)."""
    from .context.prompt import WORKSPACE_ROOT_LABEL

    if not isinstance(conversation, list):
        return None
    for message in conversation:
        if not isinstance(message, dict) or message.get("role") != "system":
            continue
        content = message.get("content")
        if not isinstance(content, str):
            continue
        for line in content.splitlines():
            if line.startswith(WORKSPACE_ROOT_LABEL):
                root = line[len(WORKSPACE_ROOT_LABEL) :].strip()
                if root.startswith("/") or (len(root) > 2 and root[1] == ":"):
                    return root
    return None


#: A session's own copy of what the chat list says about it (ERR2B-04).
META_NAME = "meta.json"
#: The row fields a rebuild needs and the session folder did not hold.
META_FIELDS = (
    "workspace_path",
    "title",
    "auto_title",
    "archived",
    "preset",
    "engine",
    "created_at",
    "worktree",
)
#: Kept even when empty: a title cleared on purpose, a worktree closed.
_KEEP_EMPTY = ("title", "auto_title", "worktree")


def meta_of(row: dict[str, Any]) -> dict[str, Any]:
    return {key: row.get(key) for key in META_FIELDS}


def _wanted(meta: dict[str, Any]) -> dict[str, Any]:
    return {
        k: v for k, v in meta.items() if k in META_FIELDS and (v is not None or k in _KEEP_EMPTY)
    }


def write_meta(sessions_dir: Path, session_id: str, meta: dict[str, Any]) -> bool:
    """Keep ``sessions/<id>/meta.json`` (owner-only, atomic) in an existing folder.

    True when it landed. A folder that does not exist yet (its first event
    makes it) or any more (deleted) gets nothing: a meta there would bring
    a deleted chat back on the next rebuild.
    """
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return False
    folder = sessions_dir / session_id
    if not folder.is_dir():
        return False
    tmp = folder / f".{META_NAME}.tmp"
    try:
        tmp.write_text(json.dumps(meta), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, folder / META_NAME)
    except OSError as e:
        with contextlib.suppress(OSError):
            tmp.unlink()
        fields = {"session_id": session_id, "error": str(e)}
        log.warning("could not keep a session's meta", extra={"extra_fields": fields})
        return False
    return True


def read_meta(folder: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads((folder / META_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _from_events(folder: Path) -> tuple[str | None, str]:
    """The newest workspace the log names, and the first message typed.

    A session logs a ``boundary_update`` when it opens (TD-706); while its
    folder's trust is pending or declined, that names the folder. It covers
    most conversations with no ``Workspace root:`` line, not every one.
    """
    workspace: str | None = None
    first = ""
    try:
        # A write cut short mid-character leaves bytes that are not UTF-8
        # (ERR2B-05); they must not stop a recovery that already moved the
        # damaged list aside.
        handle = (folder / "events.jsonl").open(encoding="utf-8", errors="replace")
    except OSError:
        return None, ""
    with handle:
        for line in handle:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "boundary_update":
                trust = event.get("folder_trust")
                found = trust.get("folder") if isinstance(trust, dict) else None
                if isinstance(found, str) and _absolute(found):
                    workspace = found
            elif kind == "user_turn" and not first:
                typed = event.get("typed") or event.get("content")
                if isinstance(typed, str):
                    first = typed
    return workspace, first


def _absolute(root: str) -> bool:
    """POSIX ``/...``, Windows ``C:\\...`` or ``C:/...``, or a UNC share."""
    if root.startswith("/") or root.startswith("\\\\"):
        return True
    return len(root) > 2 and root[0].isalpha() and root[1] == ":" and root[2] in "\\/"


def folder_rows(sessions_dir: Path, known: set[str]) -> list[dict[str, Any]]:
    """Rows for session folders the list does not name, where the folder says enough.

    The folder's ``meta.json`` gives the row as the list last had it: its
    workspace, title, archive state, preset and worktree. Without one, the
    workspace comes from the conversation's ``Workspace root:`` line, else
    from the event log; the row is then ``idle`` and titled from its first
    message. A folder that names no workspace anywhere is left out, and one
    that cannot be read is skipped rather than stopping the rest.
    """
    rows: list[dict[str, Any]] = []
    if not sessions_dir.is_dir():
        return rows
    for folder in sorted(sessions_dir.iterdir()):
        if not folder.is_dir() or folder.name in known:
            continue
        try:
            row = _folder_row(folder)
        except Exception as e:
            fields = {"folder": folder.name, "error_type": type(e).__name__}
            log.warning("could not rebuild a chat from its folder", extra={"extra_fields": fields})
            continue
        if row is not None:
            rows.append(row)
    return rows


def _folder_row(folder: Path) -> dict[str, Any] | None:
    from .session_store import title_from_user_message

    try:
        conversation: Any = json.loads((folder / "conversation.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        conversation = None
    meta = read_meta(folder) or {}
    workspace = meta.get("workspace_path")
    first = _first_user_text(conversation)
    if not isinstance(workspace, str) or not _absolute(workspace):
        workspace = _workspace_from(conversation)
    if workspace is None or not first:
        logged, typed = _from_events(folder)
        workspace = workspace or logged
        first = first or typed
    if workspace is None:
        return None
    title = title_from_user_message(first)
    modified = datetime.fromtimestamp(folder.stat().st_mtime, UTC).isoformat()
    row: dict[str, Any] = {
        "session_id": folder.name,
        "workspace_path": workspace,
        "state": "idle",
        "created_at": modified,
        "updated_at": modified,
        "title": title,
        "auto_title": title,
    }
    kept = _wanted(meta)
    kept.pop("workspace_path", None)
    row.update(kept)
    return row


def apply_meta(row: dict[str, Any], folder: Path) -> dict[str, Any]:
    """A row from ``.bak`` (one save behind) with its folder's newer meta over it."""
    meta = read_meta(folder)
    if not meta:
        return row
    newer = _wanted(meta)
    workspace = newer.get("workspace_path")
    if not isinstance(workspace, str) or not _absolute(workspace):
        newer.pop("workspace_path", None)
    return {**row, **newer}
