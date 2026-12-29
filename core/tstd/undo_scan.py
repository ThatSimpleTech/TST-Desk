"""What lies in a project's folder, for the undo store (TD-5585).

A look goes through the folder by ``stat`` alone. A file is read only when its
stamp (size, times, inode) is another than at the look before, so a look at
which nothing changed costs a few microseconds a file.

Paths are bytes below the project's top with ``/`` between the parts, as the
disk gives them: a name that is no text is kept like any other.

Left out, and named by :class:`Walk` where a person could miss it:

- folders that a package manager or tool fills again (``worktree_results``
  keeps that list), and folders with a ``CACHEDIR.TAG``;
- the app's own files in ``.tst`` and its data folder;
- a file that can't be read, and one that lies online only: reading it would
  download it.

A project's ``.git`` is looked at too: everything in it but the objects, which
never change once written and are linked as they are (:mod:`tstd.undo_git`).
"""

from __future__ import annotations

import errno
import os
import stat
import sys
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

from .worktree_results import _MARKED_FOLDERS, _SHARED_TST, _TOOL_FOLDERS

WINDOWS = sys.platform == "win32"

#: The disk's clock ticks this coarsely at worst: a file written twice within
#: one tick has one stamp for two contents. A younger stamp is read again.
RACY_NS = 20_000_000
#: The same on a disk that keeps whole or even seconds (FAT, old Mac disks).
RACY_WHOLE_SECONDS_NS = 2_000_000_000

#: Before a stamp that could stand for another content as well: no stamp on the
#: disk is like it, so the file is read again.
UNSURE = "?"

#: Begins the name of a file that is on its way back to its place
#: (:mod:`tstd.undo_back`): never the project's own.
HALF = b".tstd-undo-"

#: The mark of a folder that a tool can fill again (bford.info/cachedir).
_CACHE_TAG = b"CACHEDIR.TAG"
_TOOL_NAMES = frozenset(os.fsencode(name) for name in _TOOL_FOLDERS)
_SINGLE_MARKS = frozenset(os.fsencode(m) for m, _ in _MARKED_FOLDERS if "/" not in m)
_DEEP_MARKS = tuple(os.fsencode(m) for m, _ in _MARKED_FOLDERS if "/" in m)
_TST_SHARED = frozenset(os.fsencode(name) for name in _SHARED_TST)

#: A file whose content lies online only: macOS ``SF_DATALESS``; Windows
#: ``OFFLINE``, ``RECALL_ON_OPEN`` and ``RECALL_ON_DATA_ACCESS``.
_MAC_DATALESS = 0x40000000
_WIN_ONLINE = 0x1000 | 0x40000 | 0x400000

#: How often a file that changes while it is read is read again.
_READ_TRIES = 3


class Unreadable(Exception):
    """A file that is there and can't be kept; ``why`` is one of the words of ``WHY``."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


def stamp_of(st: os.stat_result) -> str:
    """What changes when a file does.

    ``st_ino`` and the change time are left out on Windows: a folder's listing
    carries no inode there, and ``st_ctime`` is when the file was made.
    """
    if WINDOWS:
        return f"{st.st_size}:{st.st_mtime_ns}"
    return f"{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}:{st.st_ino}"


def changed_at(st: os.stat_result) -> int:
    """When the file last changed, by the disk's clock.

    A program can set the modification time, but not the change time.
    """
    return st.st_mtime_ns if WINDOWS else st.st_ctime_ns


def racy(st: os.stat_result, now_ns: int) -> bool:
    """Whether another write could still leave this very stamp."""
    at = changed_at(st)
    whole = at % 1_000_000_000 == 0 and st.st_mtime_ns % 1_000_000_000 == 0
    return at > now_ns - (RACY_WHOLE_SECONDS_NS if whole else RACY_NS)


def online_only(st: os.stat_result) -> bool:
    return bool(
        getattr(st, "st_flags", 0) & _MAC_DATALESS
        or getattr(st, "st_file_attributes", 0) & _WIN_ONLINE
    )


def in_git(path: bytes) -> bool:
    return path.startswith(b".git/") or b"/.git/" in path


@dataclass
class Walk:
    """One look at the whole folder: iterate it, then read ``left`` and ``object_folders``.

    ``left`` maps each path that was not looked into to why; ``object_folders``
    are the stores of git objects met on the way.
    """

    top: bytes
    not_into: frozenset[bytes] = frozenset()  # absolute, ``normcase``: the app's data folder
    left: dict[bytes, str] = field(default_factory=dict)
    object_folders: list[bytes] = field(default_factory=list)
    halves: list[bytes] = field(default_factory=list)  # left by a kill in a putting back

    def __iter__(self) -> Iterator[tuple[bytes, os.stat_result]]:
        """Every file, link and folder below the top, with its ``lstat``."""
        stack = [b""]
        while stack:
            rel = stack.pop()
            here = self.top + b"/" + rel if rel else self.top
            try:
                with os.scandir(here) as listing:
                    entries = list(listing)
            except OSError as e:
                if e.errno != errno.ENOENT:  # gone meanwhile: the next look sees that
                    self.left[rel] = "read"
                continue
            below = rel + b"/" if rel else b""
            inside_git = in_git(b"/" + below)
            if rel and not inside_git and self._made_again(rel, here, entries):
                self.left[rel] = "tool"
                continue
            own_tst = rel == b".tst" or rel.endswith(b"/.tst")
            repository = inside_git and _holds_objects(rel, entries)
            for entry in entries:
                name = entry.name
                path = below + name
                try:
                    folder = entry.is_dir(follow_symlinks=False)
                    if own_tst and name not in _TST_SHARED:
                        continue
                    if folder:
                        if repository and name == b"objects":
                            self.object_folders.append(path)
                            continue
                        if self.not_into and os.path.normcase(here + b"/" + name) in self.not_into:
                            self.left[path] = "own"
                            continue
                        stack.append(path)
                    elif inside_git and name.endswith(b".lock"):
                        continue  # git's own, for the length of one git command
                    elif name.startswith(HALF):
                        self.halves.append(path)
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError as e:
                    if e.errno != errno.ENOENT:
                        self.left[path] = "read"
                    continue
                yield path, st

    @staticmethod
    def _made_again(rel: bytes, here: bytes, entries: list[os.DirEntry[bytes]]) -> bool:
        """A folder that a tool fills: by a name only a tool uses, or by the mark it leaves."""
        if rel.rpartition(b"/")[2] in _TOOL_NAMES:
            return True
        names = {entry.name for entry in entries}
        if _CACHE_TAG in names or not _SINGLE_MARKS.isdisjoint(names):
            return True
        return any(
            mark.partition(b"/")[0] in names and os.path.lexists(here + b"/" + mark)
            for mark in _DEEP_MARKS
        )


def hides(left: Mapping[bytes, str], path: bytes) -> bool:
    """Whether *path* lies in a folder that a look with this ``left`` did not go into."""
    if not left:
        return False
    if path in left or b"" in left:
        return True
    cut = path.rfind(b"/")
    while cut > 0:
        if path[:cut] in left:
            return True
        cut = path.rfind(b"/", 0, cut)
    return False


def _holds_objects(rel: bytes, entries: list[os.DirEntry[bytes]]) -> bool:
    """Whether a folder's ``objects`` are git's: its own, a submodule's, git-lfs's or git-annex's.

    A branch may be called ``objects`` as well; its folder has no ``HEAD``.
    """
    if rel.rpartition(b"/")[2] in (b".git", b"lfs", b"annex"):
        return True
    return any(entry.name == b"HEAD" for entry in entries)


def look_at(top: bytes, path: bytes) -> os.stat_result | None:
    """``lstat`` of one named path; None when nothing is there or a link leads away from it."""
    parts = path.split(b"/")
    here = top
    try:
        for part in parts[:-1]:
            here = here + b"/" + part
            if not stat.S_ISDIR(os.lstat(here).st_mode):
                return None
        return os.lstat(here + b"/" + parts[-1])
    except (FileNotFoundError, NotADirectoryError):
        return None


def read_whole(full: bytes, limit: int) -> tuple[bytes, os.stat_result, bool]:
    """A file's bytes, its ``stat``, and whether the two belong together for certain.

    Not for certain means that the file changed during every try, or so lately
    that one more write would not show: the next look must read it again.
    A file that has grown to *limit* or more meanwhile comes back cut there;
    the caller sees that by its size.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(full, flags)
    except FileNotFoundError:
        raise
    except OSError as e:
        raise Unreadable("read") from e
    try:
        for _ in range(_READ_TRIES):
            began = time.time_ns()
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                raise Unreadable("special")
            os.lseek(fd, 0, os.SEEK_SET)
            data = _read(fd, before.st_size, limit)
            after = os.fstat(fd)
            if stamp_of(before) == stamp_of(after) and len(data) == after.st_size:
                return data, after, not racy(after, began)
        return data, after, False
    except OSError as e:
        raise Unreadable("read") from e
    finally:
        os.close(fd)


def _read(fd: int, size: int, limit: int) -> bytes:
    """Up to *limit* bytes. One byte more than *size* is asked for, to notice growth."""
    first = os.read(fd, min(size + 1, limit))
    if len(first) != size:
        parts = [first]
        got = len(first)
        while got < limit and (more := os.read(fd, min(1 << 20, limit - got))):
            parts.append(more)
            got += len(more)
        return b"".join(parts)
    return first


__all__ = [
    "HALF",
    "RACY_NS",
    "UNSURE",
    "WINDOWS",
    "Unreadable",
    "Walk",
    "changed_at",
    "hides",
    "in_git",
    "look_at",
    "online_only",
    "racy",
    "read_whole",
    "stamp_of",
]
