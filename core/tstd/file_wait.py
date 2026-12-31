"""A file that a turn waits for (TD-5602): until it is there and written, or has changed.

Whether it is written cannot be seen from outside. It counts as written once two looks in a
row found it as it was. A change is another size, time or file, so one that takes the name of
the old one counts too. Nothing is opened: a look is one ``stat``.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: From the end of one look to the next.
LOOK_SECS = 2.0
#: So many looks in a row have to find it as it was.
_STILL = 2
#: So much older than it is may a file look: its time goes in ticks, on Windows of 16 ms.
_TICK_SECS = 0.02

#: Size, time of the last change in ns, and which file it is.
Seen = tuple[int, int, int]


def look(path: str) -> os.stat_result | None:
    """The file as it is now, None when it is not there."""
    try:
        return os.stat(path)
    except (OSError, ValueError):
        return None


def _seen(found: os.stat_result | None) -> Seen | None:
    return (found.st_size, found.st_mtime_ns, found.st_ino) if found is not None else None


@dataclass
class FileWait:
    """The file of one wait."""

    path: str
    #: What the agent and the person read: its path in the project, or the whole one.
    name: str
    #: How it was when the wait began, also before a restart. None: it was not there.
    first: Seen | None
    now: Seen | None
    came: asyncio.Event = field(default_factory=asyncio.Event)

    async def watch(self) -> None:
        """Look until it is there and written, or has changed."""
        still = 0
        while not self.came.is_set():
            await asyncio.sleep(LOOK_SECS)
            seen = _seen(await asyncio.to_thread(look, self.path))
            still = still + 1 if seen is not None and seen == self.now else 0
            self.now = seen
            if still >= _STILL and seen != self.first:
                self.came.set()

    def refresh(self) -> None:
        """Read the file's current state once when woken by something else between polls."""
        self.now = _seen(look(self.path))

    def said(self) -> str:
        """How it stands, for the agent."""
        if self.now is None:
            return f"{self.name} is {'gone' if self.first else 'not there yet'}."
        if self.now == self.first:
            return f"{self.name} has not changed."
        how = f"{self.name} {'has changed' if self.first else 'is there now'}"
        return f"{how}." if self.came.is_set() else f"{how}, but may not be complete yet."

    def row(self) -> dict[str, Any]:
        """It as ``turn.json`` keeps it."""
        return {"file": self.path, "first": list(self.first) if self.first else None}


def begin(path: str, workspace: str, kept: Mapping[str, Any] | None, asked: float) -> FileWait:
    """The wait for *path*, as it begins or as a restart *kept* it. Blocking: it looks once.

    *asked*: when the model was asked for this call. What came or changed after that the
    agent cannot know of, so it is what the agent waits for.
    """
    found = look(path)
    now = _seen(found)
    if kept is not None:
        first = kept.get("first")
        was = (
            (first[0], first[1], first[2]) if isinstance(first, list) and len(first) == 3 else None
        )
    else:
        # ``st_ctime``: when it got its name, except on Windows.
        news = found is not None and max(found.st_mtime, found.st_ctime) > asked - _TICK_SECS
        was = None if news else now
    return FileWait(path, _name(path, workspace), was, now)


def _name(path: str, workspace: str) -> str:
    for folder in (workspace, os.path.realpath(workspace)):
        if Path(path).is_relative_to(folder):
            return Path(path).relative_to(folder).as_posix()
    return Path(path).as_posix()


__all__ = ["LOOK_SECS", "FileWait", "begin", "look"]
