"""Folders that a tool fills again, for the undo store (TD-5585).

``worktree_results`` keeps the list: a folder is a tool's by a name that only
a tool uses (``node_modules``), or by the mark that a tool leaves in it
(``pyvenv.cfg``); a ``CACHEDIR.TAG`` is such a mark too. What a tool puts there
is left out. What it doesn't put there is somebody's, and is covered: a file
lying loose in such a folder, a program beside a ``pyvenv.cfg``, the patches
that yarn's users write in ``.yarn``.

A folder that is left out stands as ``tool:<its name or mark>``, so that later
one can tell what was left out in it and what wasn't.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from fnmatch import fnmatchcase

from .undo_place import Place
from .worktree_results import _MARKED_FOLDERS, _TOOL_FOLDERS

#: The mark of a folder that a tool can fill again (bford.info/cachedir).
_CACHE_TAG = "CACHEDIR.TAG"
_TOOL = "tool:"

#: Of each name or mark, the files that the tool puts directly in the folder.
_FILES: Mapping[str, tuple[str, ...]] = {
    **_TOOL_FOLDERS,
    **dict(_MARKED_FOLDERS),
    _CACHE_TAG: (_CACHE_TAG,),
}
#: Folders in a tool's folder that are written by people and kept in git.
_OWN_FOLDERS: Mapping[str, frozenset[str]] = {
    ".yarn": frozenset({"patches", "plugins", "releases", "sdks", "versions"}),
}
#: The other way round: only these are the tool's, on every system.
_ONLY_FOLDERS: Mapping[str, frozenset[str]] = {
    "pyvenv.cfg": frozenset(
        {"bin", "lib", "lib32", "lib64", "include", "share", "etc", "man", "scripts", "local"}
    ),
}
_NAMES = {os.fsencode(name): name for name in _TOOL_FOLDERS}
_MARKS = {os.fsencode(m): m for m in (*(m for m, _ in _MARKED_FOLDERS), _CACHE_TAG)}


def whose(rel: bytes, place: Place, names: set[bytes]) -> str | None:
    """Which tool the folder *rel* belongs to, as ``left`` says it; None for nobody's."""
    if (name := _NAMES.get(rel.rpartition(b"/")[2])) is not None:
        return _TOOL + name
    for mark, text in _MARKS.items():
        folder, _, deeper = mark.partition(b"/")
        if folder in names and (not deeper or _has(place, folder, deeper)):
            return _TOOL + text
    return None


def _has(place: Place, folder: bytes, name: bytes) -> bool:
    try:
        with place.folder(folder) as inner:
            return inner.lstat(name) is not None
    except OSError:
        return False


def is_tools(tool: str, name: bytes, *, folder: bool = False, link: bool = False) -> bool:
    """Whether the tool made *name*, which lies directly in its folder."""
    kind, text = tool.removeprefix(_TOOL), os.fsdecode(name)
    if folder:
        only = _ONLY_FOLDERS.get(kind)
        if only is not None:
            return text.lower() in only
        return text not in _OWN_FOLDERS.get(kind, ())
    return link or text.startswith(".") or any(fnmatchcase(text, p) for p in _FILES[kind])


def hides(left: Mapping[bytes, str], path: bytes) -> bool:
    """Whether a look with this ``left`` did not go to *path*."""
    if not left:
        return False
    if path in left or b"" in left:
        return True
    cut = path.rfind(b"/")
    end = len(path)
    while cut > 0:
        why = left.get(path[:cut])
        if why is not None:
            deeper = end < len(path)
            if not why.startswith(_TOOL) or is_tools(why, path[cut + 1 : end], folder=deeper):
                return True
        end, cut = cut, path.rfind(b"/", 0, cut)
    return False


def under(left: Mapping[bytes, str], path: bytes) -> bool:
    """Whether *path* lies in a folder that is left out, or is one, whoever made it."""
    if not left or b"" in left or path in left:
        return bool(left)
    cut = path.rfind(b"/")
    while cut > 0:
        if path[:cut] in left:
            return True
        cut = path.rfind(b"/", 0, cut)
    return False


def said(why: str) -> str:
    """The word for a person's eyes: which tool it was is of no use there."""
    return "tool" if why.startswith(_TOOL) else why


__all__ = ["hides", "is_tools", "said", "under", "whose"]
