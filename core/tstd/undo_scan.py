"""What lies in a project's folder, for the undo store (TD-5585).

A look goes through the folder by ``stat`` alone. A file is read only when its
stamp (size, times, inode) is another than at the look before, so a look at
which nothing changed costs a few microseconds a file.

Paths are bytes below the project's top with ``/`` between the parts, as the
disk gives them: a name that is no text is kept like any other.

Left out, and named by :class:`Walk` where a person could miss it:

- what a package manager or tool put into a folder of its own and can put
  there again (:mod:`tstd.undo_tools`);
- the app's own files in ``.tst`` and its data folder;
- a file that can't be read, and one that lies online only: reading it would
  download it.

A project's ``.git`` is looked at too: everything in it but the objects, which
never change once written and are linked as they are (:mod:`tstd.undo_git`).
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import signal
import stat
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, cast

from .undo_place import WINDOWS, Place, look_at, reach
from .undo_tools import is_tools, whose
from .worktree_results import OWN_TST

if sys.platform == "linux":
    import fcntl

    _F_SETSIG = 10  # not in Python's fcntl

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

#: What the app writes itself below ``.tst``. Whatever else is there is the project's.
_OWN_TST = frozenset(os.fsencode(name.rstrip("/")) for name in (*OWN_TST, "memory/"))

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
    are the stores of git objects met on the way. While a path is in hand,
    ``place`` is the open folder it lies in.
    """

    top: bytes
    not_into: frozenset[bytes] = frozenset()  # absolute, ``normcase``: the app's data folder
    left: dict[bytes, str] = field(default_factory=dict)
    object_folders: list[bytes] = field(default_factory=list)
    halves: list[bytes] = field(default_factory=list)  # left by a kill in a putting back
    place: Place | None = None

    def __iter__(self) -> Iterator[tuple[bytes, os.stat_result]]:
        """Every file, link and folder with its ``lstat``; "" is the top itself.

        Where a link or a file lies in the top's place, that is all there is.
        """
        try:
            yield b"", os.lstat(self.top)
        except OSError:
            return
        stack = [b""]
        while stack:
            rel = stack.pop()
            try:
                place = reach(self.top, rel, listed=True)
            except (FileNotFoundError, NotADirectoryError):
                continue  # gone or replaced meanwhile: the next look sees that
            except OSError:
                self.left[rel] = "read"
                continue
            with place:
                self.place = place
                try:
                    entries = place.entries()
                except OSError:
                    self.left[rel] = "read"
                    continue
                yield from self._folder(rel, place, entries, stack)
        self.place = None

    def _folder(
        self,
        rel: bytes,
        place: Place,
        entries: list[tuple[bytes, os.DirEntry[Any]]],
        stack: list[bytes],
    ) -> Iterator[tuple[bytes, os.stat_result]]:
        below = rel + b"/" if rel else b""
        inside_git = in_git(b"/" + below)
        names = {name for name, _ in entries}
        tool = whose(rel, place, names) if rel and not inside_git else None
        if tool is not None:
            self.left[rel] = tool
        in_tst = (b"/" + below).partition(b"/.tst/")
        repository = inside_git and _holds_objects(rel, names)
        for name, entry in entries:
            path = below + name
            try:
                folder = entry.is_dir(follow_symlinks=False)
                if in_tst[1] and in_tst[2] + name in _OWN_TST:
                    continue
                if tool is not None and is_tools(
                    tool, name, folder=folder, link=entry.is_symlink()
                ):
                    continue
                if folder:
                    if repository and name == b"objects":
                        self.object_folders.append(path)
                        continue
                    if self.not_into:
                        full = os.path.normcase(self.top + b"/" + path)
                        if full in self.not_into:
                            self.left[path] = "own"
                            continue
                    stack.append(path)
                elif inside_git and name.endswith(b".lock"):
                    continue  # git's own, for the length of one git command
                elif name.startswith(HALF):
                    self.halves.append(path)
                    continue
                st = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError:
                self.left[path] = "read"
                continue
            yield path, st


def _holds_objects(rel: bytes, names: set[bytes]) -> bool:
    """Whether a folder's ``objects`` are git's: its own, a submodule's, git-lfs's or git-annex's.

    A branch may be called ``objects`` as well; its folder has no ``HEAD``.
    """
    if rel.rpartition(b"/")[2] in (b".git", b"lfs", b"annex"):
        return True
    return b"HEAD" in names


def _open(path: bytes, folder: int | None) -> int:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    try:
        return os.open(path, flags, dir_fd=folder)
    except FileNotFoundError:
        raise
    except OSError as e:
        raise Unreadable("read") from e


def read_piece(path: bytes, at: int, size: int, folder: int | None = None) -> bytes:
    """Up to *size* bytes of a file from *at* on. *path* as in :func:`read_whole`."""
    fd = _open(path, folder)
    try:
        os.lseek(fd, at, os.SEEK_SET)
        return os.read(fd, size)
    except OSError as e:
        raise Unreadable("read") from e
    finally:
        os.close(fd)


def read_whole(
    path: bytes, limit: int, folder: int | None = None
) -> tuple[bytes, os.stat_result, bool]:
    """A file's bytes, its ``stat``, and whether the two belong together for certain.

    *path* is a name in the open *folder*, when that is given.

    Not for certain means that the file changed during every try, or so lately
    that one more write would not show: the next look must read it again.
    A file that has grown to *limit* or more meanwhile comes back cut there;
    the caller sees that by its size.
    """
    fd = _open(path, folder)
    try:
        for _ in range(_READ_TRIES):
            began = time.time_ns()
            push_out(fd)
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


def _find_push() -> Callable[..., int] | None:
    if sys.platform != "linux":
        return None
    try:
        push = ctypes.CDLL(None).sync_file_range
    except (OSError, AttributeError):
        return None
    push.argtypes = [ctypes.c_int, ctypes.c_int64, ctypes.c_int64, ctypes.c_uint]
    return cast(Callable[..., int], push)


_push = _find_push()


def push_out(fd: int) -> None:
    """Send what programs wrote into the file through a memory map on its way to the disk.

    Only the first such write into a page moves the file's time, until the page
    is written out: the next one would not show. Nothing is waited for, and it
    is done only where a program has the file open for writing. Linux only.
    """
    if _push is not None and _is_written_to(fd):
        _push(fd, 0, 0, 2)  # SYNC_FILE_RANGE_WRITE


def _is_written_to(fd: int) -> bool:
    """Whether a program has the file open, or mapped, for writing; True when nobody can say.

    Linux gives a read lease only when none has. It is handed back at once.
    Who opens the file in between waits for that, and Linux tells this process
    with a signal: one that does nothing, for the usual one would end it.
    """
    if sys.platform == "linux":
        with contextlib.suppress(OSError):
            fcntl.fcntl(fd, _F_SETSIG, signal.SIGURG)
            fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_RDLCK)
            fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
            return False
    return True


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
    "in_git",
    "look_at",
    "online_only",
    "push_out",
    "racy",
    "read_piece",
    "read_whole",
    "stamp_of",
]
