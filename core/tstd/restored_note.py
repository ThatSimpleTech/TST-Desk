"""What the agent is told after the person put files back (TD-5585).

"Restore files to here" changes the project behind the agent's back, and it would go on as
if its edits were still there. So the person's next message carries one note with the names,
once. Like the time a message was sent it is for the agent alone: the chat doesn't show it,
and it is none of the person's words (``chat_history_rows.typed_text``).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .protocol import DaemonEvent, FilesRestored, TurnComplete, UserTurn

RESTORED_NOTE_PREFIX = "[TST Desk: files the user put back]"
#: So many names of each kind, then "and N more".
_NAMES = 20

_HEAD = (
    f"{RESTORED_NOTE_PREFIX} Since the last message the user put files of this project back to "
    "an earlier state, so they may not hold what you last wrote or read there."
)
_TAIL = "Read such a file again before you rely on it."
_GIT = "The branch, the commits and what is staged went back too, in: "


@dataclass
class _State:
    """What the restores of a while come to, each by its full path."""

    files: dict[str, bool] = field(default_factory=dict)  # False: deleted
    git: dict[str, bool] = field(default_factory=dict)

    def copy(self) -> _State:
        return _State(dict(self.files), dict(self.git))


def _never_seen(
    events: Sequence[DaemonEvent], unseen: Callable[[UserTurn], bool]
) -> list[FilesRestored]:
    """The restores since the last message that the agent read, oldest first."""
    found: list[FilesRestored] = []
    blocked = False
    for event in reversed(events):
        if isinstance(event, FilesRestored):
            found.insert(0, event)
        elif isinstance(event, TurnComplete):
            blocked = event.error_code == "hook_blocked"
        elif isinstance(event, UserTurn):
            if not blocked and not unseen(event):
                break
            blocked = False
    return found


def _came_to(restores: Sequence[FilesRestored]) -> _State:
    """A restore that was itself undone leaves its files as they were before it."""
    now = _State()
    before: dict[int, _State] = {}
    for one in restores:
        was = before.get(one.undoes) if one.undoes is not None else None
        before[one.seq] = now.copy()
        files = {**dict.fromkeys(one.restored, True), **dict.fromkeys(one.removed, False)}
        _enter(now.files, one.root, files, None if was is None else was.files)
        git = dict.fromkeys(one.git_state, True)
        _enter(now.git, one.root, git, None if was is None else was.git)
    return now


def _enter(
    held: dict[str, bool], root: str, new: dict[str, bool], old: dict[str, bool] | None
) -> None:
    """The *new* names into *held*; when they went back to how they were, that is in *old*."""
    for name, how in new.items():
        path = os.path.normpath(os.path.join(root, name))
        if old is None:
            held[path] = how
        elif path in old:
            held[path] = old[path]
        else:
            held.pop(path, None)


def _named(paths: Sequence[str], workspace: str) -> str:
    """*paths* as the agent names files, the first of them."""
    shown = []
    for path in paths[:_NAMES]:
        name = os.path.relpath(path, workspace) if _within(path, workspace) else path
        name = "the project's own repository" if name == "." else name
        # A name can hold a line break, and must not end the note.
        shown.append(name if name.isprintable() else json.dumps(name))
    more = len(paths) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more else "")


def _within(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _nobody(_turn: UserTurn) -> bool:
    return False


def restored_note(
    events: Sequence[DaemonEvent],
    workspace: str,
    unseen: Callable[[UserTurn], bool] = _nobody,
) -> str:
    """The note for the message about to be logged in *events*; empty when there is nothing new.

    *unseen* names further messages that went to the agent without one. Reads the disk only
    when there was a restore: call it off the event loop.
    """
    restores = _never_seen(events, unseen)
    if not restores:
        return ""
    came_to, top = _came_to(restores), os.path.realpath(workspace)
    back = [path for path, there in came_to.files.items() if there]
    gone = [path for path, there in came_to.files.items() if not there]
    lines = [
        *([f"Put back: {_named(back, top)}."] if back else []),
        *([f"Deleted: {_named(gone, top)}."] if gone else []),
        *([f"{_GIT}{_named(list(came_to.git), top)}."] if came_to.git else []),
    ]
    return "\n".join([_HEAD, *lines, _TAIL]) if lines else ""


def with_restored_note(content: Any, note: str) -> Any:
    """A user message's *content* with the *note* after the person's words."""
    if not note:
        return content
    if isinstance(content, str):
        return f"{content}\n\n{note}"
    return [*content, {"type": "text", "text": note}]


__all__ = ["RESTORED_NOTE_PREFIX", "restored_note", "with_restored_note"]
