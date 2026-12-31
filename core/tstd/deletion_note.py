"""The chats whose deletion is under way (TD-5606).

A deletion takes the chat's folder, its row in the list and the row in the
list's ``.bak``. A hard stop between two of them left a chat that was listed
and could not be opened, or a deleted chat's title in the ``.bak``. So its id
is noted before the first step and dropped after the last, and a start
finishes every deletion that is still noted.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from pathlib import Path

from .data_version import read_only
from .logging import get_logger

log = get_logger("tstd.deletion_note")

DELETING_FILE = "deleting.json"
_lock = threading.Lock()


def being_deleted(data_dir: Path) -> list[str]:
    """The ids noted in *data_dir*. Each is the name of a folder to delete, so
    what is not one plain name is left out."""
    try:
        ids = json.loads((data_dir / DELETING_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(ids, list):
        return []
    return [i for i in ids if isinstance(i, str) and i not in ("", "..") and Path(i).name == i]


def note(data_dir: Path, session_id: str) -> None:
    _change(data_dir, session_id, noted=True)


def drop(data_dir: Path, session_id: str) -> None:
    _change(data_dir, session_id, noted=False)


def _change(data_dir: Path, session_id: str, *, noted: bool) -> None:
    """Add or remove one id. A failure is logged: the deletion itself goes on."""
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return
    path = data_dir / DELETING_FILE
    tmp = ""
    with _lock:
        ids = [i for i in being_deleted(data_dir) if i != session_id]
        if noted:
            ids.append(session_id)
        try:
            if not ids:
                path.unlink(missing_ok=True)
                return
            fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=f".{DELETING_FILE}.", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(ids, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except OSError as e:
            log.warning("deletion not noted", extra={"extra_fields": {"error": str(e)}})
            if tmp:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
