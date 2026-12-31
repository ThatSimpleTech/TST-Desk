"""Who changed a file: the undo store's bookkeeping of open calls (TD-5585).

A look at the disk says *that* a file changed since the look before, never who
did it. What is known is which calls ran in between. So every look books what
it finds to all who may have done it:

- nobody's call ran: the person did it, or a program of theirs;
- one call ran: that call, unless something speaks against it;
- several ran: all of them, and for each chat it isn't certain.

Against a call speaks

- that the file changed after the call had ended, or while the look before the
  call was still going on (by the disk's own time for the file);
- that the person changed this very file since the chat's last message;
- that no look could be made before the call, or that the engine ended during it.

A file tool names its paths, and may have changed those only. It counts for them
from its start until a look has seen what it did: when another call's look comes
first, both may have done it. And a command of another chat that ran at the same
time may have written into the same file, so then it isn't certain either. But
the tool also says what it wrote: a file that holds just that is its doing,
whoever else was at work.

What nobody can see from outside: that a person saves a file which a command,
running at that moment, had nothing to do with. If nothing above speaks for
it, it is booked to the command.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Literal

from .undo_scan import in_git

By = Literal["this", "hand", "other_chat", "running", "unsure"]

#: Marks a booking that something speaks against.
DOUBT = "?"

#: So many calls are kept one by one for a folder that is never looked at.
_MANY = 100


@dataclass(eq=False)
class Call:
    """One call that may change files. ``paths`` is None for one that may change any."""

    session: str
    call_id: str
    paths: frozenset[bytes] | None = None
    running: bool = False  # it has returned; the program it started goes on
    look_began: int = 0  # when the look before it began, by this computer's clock
    began: int = 0  # when that look was done, and the call could begin
    ended: int | None = None  # when it returned, before the look after it
    point: int = 0  # the point before it
    cut: bool = False  # no look before it, or the engine ended while it ran
    top: bytes = b""  # the folder that ``paths`` are below

    def may(self, top: bytes, path: bytes) -> bool:
        """Whether the call can have changed *path* of the folder *top*."""
        return self.paths is None or _joined(top, path) in _reach(self.top, self.paths)

    def ran_since(self, moment: int) -> bool:
        return self.ended is None or self.ended >= moment

    @property
    def token(self) -> str:
        """``j``: a program that goes on, ``f``: a file tool, ``c``: any other call."""
        kind = "j" if self.running else "c" if self.paths is None else "f"
        return f"{kind}:{self.session}"


def _joined(top: bytes, path: bytes) -> bytes:
    return top + b"/" + path if path else top


@lru_cache(maxsize=256)
def _reach(top: bytes, paths: frozenset[bytes]) -> frozenset[bytes]:
    """*paths* and the folders above them, which a tool makes when they aren't there."""
    found = set()
    for path in paths:
        while path:
            found.add(_joined(top, path))
            path = path.rpartition(b"/")[0]
    return frozenset(found)


@dataclass
class Watch:
    """The calls that touched one folder since it was last looked at as a whole.

    With each call stands whether it can reach the folder's ``.git`` only: a
    chat with its own copy of the repository shares nothing else.
    """

    top: bytes = b""
    open: list[tuple[Call, bool]] = field(default_factory=list)
    since: list[tuple[Call, bool]] = field(default_factory=list)
    #: No whole look yet since the store was opened, or the last one failed:
    #: there was a time in which nobody knows what happened.
    gap: bool = True

    def begin(self, call: Call, git_only: bool = False) -> None:
        self.open.append((call, git_only))
        self.since.append((call, git_only))

    def end(self, call: Call) -> None:
        self.open = [(c, g) for c, g in self.open if c is not call]
        if len(self.since) > _MANY:
            self._merge()

    def looked(self, booked: list[Call], began: int) -> None:
        """The whole folder was looked at, and *booked* have their share of what was found.

        What still runs can have a part in what follows. So can a call that
        ended after the look *began*: it may have changed what was seen by then.
        """
        still = {id(c) for c, _ in self.open}
        over = {
            id(c) for c in booked if id(c) not in still and (c.ended is None or c.ended < began)
        }
        self.since = [(c, g) for c, g in self.since if id(c) not in over]
        self.gap = False

    def seen(self, call: Call) -> None:
        """What the file tool *call* did was looked at: nothing that follows is its doing."""
        self.since = [(c, g) for c, g in self.since if c is not call]

    def _merge(self) -> None:
        """Make one of each chat's calls that are over: nobody looks here, but others work near."""
        still = {id(c) for c, _ in self.open}
        merged: dict[tuple[str, bool, bool, bool, bytes | None], Call] = {}
        kept = []
        for call, git_only in self.since:
            if id(call) in still:
                kept.append((call, git_only))
                continue
            named = None if call.paths is None else call.top
            key = (call.session, call.running, call.cut, git_only, named)
            one = merged.get(key)
            if one is None:
                merged[key] = replace(call, call_id="")
                continue
            one.look_began = min(one.look_began, call.look_began)
            one.began = min(one.began, call.began)
            one.ended = max(one.ended or 0, call.ended or 0)
            if one.paths is not None and call.paths is not None:
                one.paths |= call.paths
        self.since = [(call, key[3]) for key, call in merged.items()] + kept

    def find(self, session: str, call_id: str) -> Call | None:
        wanted = (session, call_id)
        return next((c for c, _ in self.open if (c.session, c.call_id) == wanted), None)

    def suspects(self, path: bytes, tool: Call | None) -> list[Call]:
        """Everybody who may have changed *path*; *tool* is the file tool that has just ended.

        The look before the tool saw *path* too, so only who ran since then can
        have a part in what is found after it.
        """
        git = in_git(path)
        calls = [c for c, only in self.since if (git or not only) and c.may(self.top, path)]
        if tool is None:
            return calls
        return [tool, *(c for c in calls if c is not tool and c.ran_since(tool.look_began))]


def booking(calls: Iterable[Call], doubt: bool = False, unseen: bool = False) -> str:
    """The suspects as the index keeps them: the same ones always give the same text.

    *unseen*: calls ran that no look stood beside, so without a suspect it
    needn't be the person either.
    """
    calls = list(calls)
    tokens = {c.token for c in calls}
    if unseen or (tokens and (doubt or any(c.cut for c in calls))):
        tokens.add(DOUBT)
    return json.dumps(sorted(tokens))


#: The booking of a change that no call was open for.
HAND = booking(())


def doubted(booked: str) -> bool:
    """Whether something speaks against those who are named."""
    return DOUBT in json.loads(booked)


def by(booked: str, chat: str) -> By:
    """How a booking looks from *chat*."""
    tokens = set(json.loads(booked))
    doubt = DOUBT in tokens
    tokens.discard(DOUBT)
    mine = {t for t in tokens if t[2:] == chat}
    if not tokens:
        return "unsure" if doubt else "hand"
    if not mine:
        return "other_chat"
    if mine != tokens:
        return "unsure"
    if mine == {f"j:{chat}"}:
        return "running"
    return "unsure" if doubt else "this"


def chats_of(booked: str) -> set[str]:
    """Every chat that may have had a part."""
    return {t[2:] for t in json.loads(booked) if t != DOUBT}


def by_command(booked: str) -> bool:
    """Whether something else than a file tool may have made the change."""
    return any(not t.startswith("f:") for t in json.loads(booked))


def together(parts: Iterable[By]) -> By:
    """One word for a file that changed several times: a word of its own only if all agree."""
    words = set(parts)
    return words.pop() if len(words) == 1 else "unsure"


class Board:
    """Tells the stores of overlapping folders about each other's calls.

    One chat may work in a project's folder, another in a folder of that
    project. And every copy of a repository shares its ``.git``.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self._watches: dict[bytes, tuple[Watch, bytes]] = {}

    def add(self, folder: bytes, repository: bytes) -> Watch:
        """A watch for *folder*, or the one it has; it learns of what runs near it already."""
        with self.lock:
            watch, _ = self._watches.get(folder, (Watch(folder), b""))
            self._watches[folder] = (watch, repository)
            known = {id(c) for c, _ in watch.open}
            for near, git_only in self.neighbours(folder):
                for call, _ in near.open:
                    if id(call) not in known:
                        watch.begin(call, git_only)
            return watch

    def remove(self, folder: bytes) -> None:
        with self.lock:
            self._watches.pop(folder, None)

    def neighbours(self, folder: bytes) -> list[tuple[Watch, bool]]:
        """The other folders a call in *folder* may reach, and whether only their ``.git``.

        Call it under ``lock``.
        """
        _watch, repository = self._watches[folder]
        near = []
        for other, (watch, theirs) in self._watches.items():
            if other == folder:
                continue
            if _overlap(folder, other):
                near.append((watch, False))
            elif theirs == repository:
                near.append((watch, True))
        return near


def _overlap(a: bytes, b: bytes) -> bool:
    return (a + b"/").startswith(b + b"/") or (b + b"/").startswith(a + b"/")


__all__ = [
    "DOUBT",
    "HAND",
    "Board",
    "By",
    "Call",
    "Watch",
    "booking",
    "by",
    "by_command",
    "chats_of",
    "doubted",
    "together",
]
