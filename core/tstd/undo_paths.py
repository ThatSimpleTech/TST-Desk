"""Paths as the undo store names them: bytes below the project's top, ``/`` between (TD-5585)."""

from __future__ import annotations

import os
import sys
import unicodedata
from collections.abc import Sequence

#: Disks there find a file under another spelling than the one it is listed by.
_LOOSE_NAMES = sys.platform in ("darwin", "win32")


def below(top: bytes, paths: Sequence[str | os.PathLike[str]]) -> frozenset[bytes] | None:
    """What *paths* name in the project *top*; those outside it are left out.

    A path that is a link counts twice: the link, and what it leads to. None
    when one is a folder: then everything has to be looked at.
    """
    start = top.rstrip(b"/\\") + os.sep.encode()
    found = set()
    for path in paths:
        full = os.path.normpath(os.path.join(top, os.fsencode(path)))
        folder, name = os.path.split(full)
        for place in {os.path.join(os.path.realpath(folder), name), os.path.realpath(full)}:
            if not place.startswith(start):
                continue
            if os.path.isdir(place) and not os.path.islink(place):
                return None
            rel = place[len(start) :].replace(os.sep.encode(), b"/")
            found.add(as_listed(top, rel) if _LOOSE_NAMES else rel)
    return frozenset(found)


def as_listed(top: bytes, path: bytes) -> bytes:
    """*path* in the spelling of the folders' own listings: ``readme.md`` for ``README.md``.

    A part that isn't there yet stays as it was given.
    """
    here, parts = top, []
    for part in path.split(b"/"):
        try:
            listed = os.listdir(here)
        except OSError:
            listed = []
        if part not in listed:
            part = next((name for name in listed if _loose(name) == _loose(part)), part)
        parts.append(part)
        here = here + b"/" + part
    return b"/".join(parts)


def _loose(name: bytes) -> str:
    return unicodedata.normalize("NFC", os.fsdecode(name)).casefold()


def names(paths: Sequence[str]) -> list[bytes]:
    """Paths that a caller took from the store. One that leads out of the project is refused.

    "." is the project's own folder.
    """
    found = []
    for path in paths:
        if path == ".":
            found.append(b"")
            continue
        name = os.fsencode(path).replace(os.sep.encode(), b"/")
        if not name or name.startswith(b"/") or {b"", b".", b".."} & set(name.split(b"/")):
            raise ValueError(f"not a path of the project: {path!r}")
        found.append(name)
    return found


def shown(path: bytes) -> str:
    """The other way round."""
    return os.fsdecode(path or b".")


__all__ = ["as_listed", "below", "names", "shown"]
