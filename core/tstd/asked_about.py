"""What a call would do something to at the moment it asks (TD-5593).

A click, a key or a write has the same arguments on another page, in another
window, on a file that somebody has changed since. So a yes is kept together
with where it was given (:mod:`tstd.held_asks`), and right before such a call
runs the dispatcher looks whether it is still there.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Stands for a file that is there and can't be read.
_UNREAD = "?"


@dataclass(frozen=True)
class About:
    """``place``: the page's site, or the window in front; "" when the call acts on neither,
    or it isn't known. ``in_front``: it is a window, and to answer the person may have put
    another one in front. ``server``: a mark of the server that a tool from outside belongs to.
    ``files``: those that the call writes, each with a mark of its content, "" when there is
    none yet. A path is the one below the folder the call works in."""

    place: str = ""
    in_front: bool = False
    server: str = ""
    files: Mapping[str, str] = field(default_factory=dict)


#: Tells of a call with these arguments, in this session, what it lands on now.
LandsOn = Callable[[dict[str, Any], object], Awaitable[About]]

_NOTHING = About()
_about: ContextVar[About] = ContextVar("asked_about", default=_NOTHING)


def asked_about() -> About:
    """What the call that asks right now is about."""
    return _about.get()


@contextlib.contextmanager
def asking_about(about: About) -> Iterator[None]:
    """Around the question. The one who asks may be several calls further down."""
    token = _about.set(about)
    try:
        yield
    finally:
        _about.reset(token)


def mark_of(what: object) -> str:
    """A mark of something that is told apart by how it is written."""
    return hashlib.sha256(repr(what).encode("utf-8", "surrogatepass")).hexdigest()


async def marks_of(paths: Mapping[str, Path]) -> dict[str, str]:
    """A mark of the content of each file, by the name it goes under."""
    if not paths:
        return {}
    return await asyncio.to_thread(lambda: {name: _mark(path) for name, path in paths.items()})


def _mark(path: Path) -> str:
    try:
        with path.open("rb") as content:
            return hashlib.file_digest(content, "sha256").hexdigest()
    except FileNotFoundError:
        return ""
    except OSError:
        return _UNREAD


def name_below(path: Path, root: Path | None) -> str:
    """*path* as somebody who works in *root* calls it."""
    if root is not None and path.is_relative_to(root):
        return path.relative_to(root).as_posix()
    return str(path)


def file_changed(names: list[str]) -> str:
    """What the agent is told instead of a write to a file that is another one by now."""
    which = ", ".join(names)
    it = "it" if len(names) == 1 else "them"
    return (
        f"Not written: {which} changed after the user was asked about this. Read {it} again "
        f"and make the change on what is there now. If that needs the user's yes, the call asks."
    )


def place_changed(then: str, now: str) -> str:
    """The same for a click or a key when the page went elsewhere while the card stood open."""
    return (
        f"Not done: the user was asked about this on {then}, and the page is on "
        f"{now or 'no site'} now. Look at the page again. The same call asks there anew."
    )


__all__ = [
    "About",
    "LandsOn",
    "asked_about",
    "asking_about",
    "file_changed",
    "mark_of",
    "marks_of",
    "name_below",
    "place_changed",
]
