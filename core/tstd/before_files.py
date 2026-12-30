"""The older state beside the new one, for a review round (TD-5600).

A round that looks at the work again can make it worse, and nobody notices without the older
state. So from the second look at the whole on, the files that changed since the one before lie
in the chat's scratch folder as they were then, under :data:`FOLDER`, and the round's note names
them. The agent compares, and copies back what was better.

They come from the undo store (:mod:`tstd.undo_store`). Left out are files that git ignores,
those whose content is never shown (``.env``), and those that the person or another chat changed
too: copied back, their part would be gone. The folder is made anew for each round, and it goes
when the turn ends or the chat is opened again.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from .held_folder import held
from .logging import get_logger
from .restore_diff import is_name_only
from .scratch import SCRATCH_PARTS, ensure_scratch
from .undo_store import Change
from .work_checks import named_files

if TYPE_CHECKING:
    from .session import Session
    from .work_points import JobPoints

log = get_logger(__name__)

#: Where they lie in the chat's scratch folder.
FOLDER = "before"
#: So many files the note names, in so many characters; of the rest it says how many they are.
_NAMED, _CHARS = 20, 600

CHANGED = "Changed since the last review round: {files}."
COMPARE = (
    " The older versions, of these files alone, are in {folder}/. Compare: where one was better, "
    "copy it back."
)
_HOW = {"added": " (new)", "removed": " (removed)", "changed": ""}
_NOT_OURS = frozenset({"hand", "other_chat"})


def _folder_name(session: Session) -> str:
    """Where older files lie in the scratch folder: each helper gets its own."""
    return f"{FOLDER}-{session.id}" if session.delegate_depth >= 1 else FOLDER


async def changed_text(session: Session, points: JobPoints) -> str:
    """What the note of a round says of the files that changed since the last look at the
    whole, which it lays out as they were. "" when there was none, or nobody can tell."""
    changes = await points.since_last_look()
    if not changes or points.last_look is None:
        return ""
    names = [f"{change.path}{_HOW[change.how]}" for change in changes]
    text = CHANGED.format(files=named_files(names, _CHARS, most=_NAMED))
    older = [change.path for change in changes if _may_lie_there(change)]
    if not older:
        return text
    top = Path(session.workspace_path)
    name = _folder_name(session)
    folder = await asyncio.to_thread(_made_anew, session.scratch_path, top, name)
    if folder is None or not await points.lay_out(points.last_look, older, folder):
        return text
    shown = "/".join((*SCRATCH_PARTS, session.scratch_id, name))
    return text + COMPARE.format(folder=shown)


def _may_lie_there(change: Change) -> bool:
    return (
        change.how != "added"
        and change.kind == "file"
        and change.lost is None
        and not is_name_only(change.path)
        and _NOT_OURS.isdisjoint((change.by, *change.parts))
    )


async def drop_before(session: Session) -> None:
    """Take the older files away: the turn is over. A helper drops only its own."""
    name = _folder_name(session)
    await asyncio.to_thread(_drop, session.scratch_path, Path(session.workspace_path), name)


def _drop(scratch: Path, top: Path | None = None, name: str = FOLDER) -> bool:
    """Whether the folder is gone. Never through a link that somebody put in its place."""
    if not os.path.lexists(scratch):
        return True
    root = top if top is not None else scratch.parent.parent.parent
    try:
        with held(scratch, root) as base:
            folder = base / name
            if folder.is_symlink() or folder.is_file():
                folder.unlink()
            elif folder.exists():
                shutil.rmtree(folder)
    except OSError as e:
        log.warning("older files stay", extra={"extra_fields": {"error": type(e).__name__}})
        return False
    return True


def _made_anew(scratch: Path, top: Path | None = None, name: str = FOLDER) -> Path | None:
    """The folder, empty; None when it can't be made, or would lie somewhere else."""
    if not ensure_scratch(scratch) or Path(os.path.realpath(scratch)) != scratch:
        return None
    root = top if top is not None else scratch.parent.parent.parent
    if not _drop(scratch, root, name):
        return None
    try:
        with held(scratch, root) as base:
            (base / name).mkdir()
    except OSError:
        return None
    return scratch / name


__all__ = ["CHANGED", "COMPARE", "FOLDER", "changed_text", "drop_before"]
