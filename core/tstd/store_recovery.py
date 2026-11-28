"""When a store file cannot be read, keep it and recover what can be (ERR2B-04).

sessions.json and scheduler/jobs.json were each read whole and believed: one
truncation or bad byte and the app started with no chats or no schedules,
said nothing, and the next save overwrote the file for good. Now:

- the unreadable file is moved to ``<name>.damaged-<UTC stamp>`` and never
  written again;
- every save first keeps the file it replaces as ``<name>.bak``, which a
  failed load falls back to;
- the chat list is rebuilt from the session folders it does not name
  (``sessions/<id>/``), as far as their own files say where they belong;
- what happened is kept as a ``Recovery`` for the daemon to tell the windows.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .data_version import read_only
from .logging import get_logger

log = get_logger("tstd.store_recovery")


@dataclass(frozen=True)
class Recovery:
    """One store that could not be read, and what came back."""

    store: str  # "sessions", "jobs" or "audit"
    kept_as: str  # the damaged file's new name, beside the store
    from_backup: int  # rows read back from <name>.bak
    rebuilt: int  # session rows rebuilt from their folders
    error: str
    #: The store could not be opened at all; this run keeps it in memory (ERR2B-06).
    memory_only: bool = False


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
        shutil.copyfile(path, tmp)
        os.chmod(tmp, 0o600)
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
)


def meta_of(row: dict[str, Any]) -> dict[str, Any]:
    return {key: row.get(key) for key in META_FIELDS}


def write_meta(sessions_dir: Path, session_id: str, meta: dict[str, Any]) -> None:
    """Keep ``sessions/<id>/meta.json`` (owner-only, atomic) in an existing folder."""
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return
    folder = sessions_dir / session_id
    if not folder.is_dir():
        # Not yet logged (its first event makes it), or deleted: a meta here
        # would bring a deleted chat back on the next rebuild.
        return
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


def read_meta(folder: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads((folder / META_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _from_events(folder: Path) -> tuple[str | None, str]:
    """The newest workspace the log names, and the first message typed.

    Every session logs a ``boundary_update`` when it opens (TD-706), and its
    folder trust names the folder: that covers a conversation with no
    ``Workspace root:`` line (28 of 183 real folders in the audit).
    """
    workspace: str | None = None
    first = ""
    try:
        handle = (folder / "events.jsonl").open(encoding="utf-8")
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
    return root.startswith("/") or (len(root) > 2 and root[1] == ":")


def folder_rows(sessions_dir: Path, known: set[str]) -> list[dict[str, Any]]:
    """Rows for session folders the list does not name, where the folder says enough.

    The folder's ``meta.json`` gives the row as the list last had it: its
    workspace, title, archive state and preset. Without one, the workspace
    comes from the conversation's ``Workspace root:`` line, else from the
    event log; the row is then ``idle`` and titled from its first message.
    A folder that names no workspace anywhere is left out.
    """
    from .session_store import title_from_user_message

    rows: list[dict[str, Any]] = []
    if not sessions_dir.is_dir():
        return rows
    for folder in sorted(sessions_dir.iterdir()):
        if not folder.is_dir() or folder.name in known:
            continue
        try:
            conversation: Any = json.loads(
                (folder / "conversation.json").read_text(encoding="utf-8")
            )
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
            continue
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
        row.update(
            {
                k: v
                for k, v in meta.items()
                if k in META_FIELDS and k != "workspace_path" and v is not None
            }
        )
        rows.append(row)
    return rows


def apply_meta(row: dict[str, Any], folder: Path) -> dict[str, Any]:
    """A row from ``.bak`` (one save behind) with its folder's newer meta over it."""
    meta = read_meta(folder)
    if not meta:
        return row
    newer = {k: v for k, v in meta.items() if k in META_FIELDS and v is not None}
    workspace = newer.get("workspace_path")
    if not isinstance(workspace, str) or not _absolute(workspace):
        newer.pop("workspace_path", None)
    return {**row, **newer}
