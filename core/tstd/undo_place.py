"""One folder of the project, held open while the undo store works in it (TD-5585).

A path is checked and then used, and in between a command may put a link where
a folder was: the store would read somebody else's files, or write over them.
So the way to a folder is opened part by part, never through a link, and
everything in it is done through the open folder. Whatever is put in its place
meanwhile, this one stays the folder it was.

Windows can't do that: there each part is looked at and then used by its name.
"""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from types import TracebackType
from typing import Any

WINDOWS = sys.platform == "win32"

_CLOSED = getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
_FOLDER = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _CLOSED
#: Linux: a folder that may be entered but not listed can be held as well.
_WAY = getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_DIRECTORY", 0) | _CLOSED
#: Linux: a name that leads through an open folder, for calls that know paths only.
_PROC = b"/proc/self/fd/"
_NAMES_BY_FD = sys.platform == "linux" and os.path.isdir(_PROC)
#: Windows' other kind of link to a folder, which passes for a folder.
_JUNCTION = 0xA0000003


class Place:
    """An open folder. ``name`` is always one part, never a path."""

    __slots__ = ("fd", "full")

    def __init__(self, fd: int | None, full: bytes) -> None:
        self.fd = fd  # None on Windows
        self.full = full  # where it lay when it was opened

    def __enter__(self) -> Place:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, e: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()

    def close(self) -> None:
        fd, self.fd = self.fd, None
        if fd is not None:
            os.close(fd)

    def at(self, name: bytes) -> bytes:
        """What to call *name* together with ``dir_fd=self.fd``."""
        return name if self.fd is not None else self.full + b"/" + name

    def path(self, name: bytes) -> bytes:
        """A path for *name*, for calls that take nothing else. Good while this is open."""
        if self.fd is not None and _NAMES_BY_FD:
            return b"%s%d/%s" % (_PROC, self.fd, name)
        return self.full + b"/" + name

    def stat(self) -> os.stat_result:
        """The folder itself."""
        return os.stat(self.full) if self.fd is None else os.fstat(self.fd)

    def entries(self) -> list[tuple[bytes, os.DirEntry[Any]]]:
        """The names in it, each with its entry. Ask that for more while this is open."""
        with os.scandir(self.full if self.fd is None else self.fd) as listing:
            return [(os.fsencode(entry.name), entry) for entry in listing]

    def lstat(self, name: bytes) -> os.stat_result | None:
        """None when there is nothing of that name."""
        try:
            return os.stat(self.at(name), dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def folder(self, name: bytes, *, listed: bool = False) -> Place:
        """The folder *name* in this one; NotADirectoryError when it is a link or a file."""
        full = self.full + b"/" + name
        if self.fd is None:
            return _by_name(full)
        return Place(_open(name, self.fd, _FOLDER if listed else _WAY), full)

    def readlink(self, name: bytes) -> bytes:
        return os.readlink(self.at(name), dir_fd=self.fd)

    def mkdir(self, name: bytes) -> None:
        os.mkdir(self.at(name), dir_fd=self.fd)

    def rmdir(self, name: bytes) -> None:
        os.rmdir(self.at(name), dir_fd=self.fd)

    def unlink(self, name: bytes) -> None:
        os.unlink(self.at(name), dir_fd=self.fd)

    def replace(self, name: bytes, by: bytes) -> None:
        """Give *by* the name *name*, over what may lie there."""
        os.replace(self.at(by), self.at(name), src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def move(self, name: bytes, into: Place, to: bytes) -> None:
        """Give *name* the name *to* in another folder, over what may lie there."""
        os.replace(self.at(name), into.at(to), src_dir_fd=self.fd, dst_dir_fd=into.fd)

    def set_mode(self, name: bytes, mode: int) -> None:
        """The rights of a file or folder, never of what a link leads to."""
        if self.fd is not None and _NAMES_BY_FD:
            fd = os.open(name, getattr(os, "O_PATH", 0) | _CLOSED, dir_fd=self.fd)
            try:
                if stat.S_ISLNK(os.fstat(fd).st_mode):
                    raise OSError(errno.ELOOP, "a link is in the way")
                os.chmod(b"%s%d" % (_PROC, fd), mode)
            finally:
                os.close(fd)
        elif self.fd is not None and os.chmod in os.supports_follow_symlinks:
            os.chmod(name, mode, dir_fd=self.fd, follow_symlinks=False)
        else:
            os.chmod(self.at(name), mode, dir_fd=self.fd)

    def set_own_mode(self, mode: int) -> None:
        """The rights of the folder itself."""
        if self.fd is None:
            os.chmod(self.full, mode)
        elif _NAMES_BY_FD:
            os.chmod(b"%s%d" % (_PROC, self.fd), mode)
        else:
            os.fchmod(self.fd, mode)

    def rmtree(self, name: bytes) -> None:
        """Take away the folder *name* and all that is in it, going through no link."""

        def again(remove: Callable[..., object], path: object, _error: object) -> None:
            if WINDOWS:  # it keeps read-only files, as git's objects are
                with contextlib.suppress(OSError):
                    os.chmod(str(path), stat.S_IRWXU)
                    remove(path)

        shutil.rmtree(os.fsdecode(self.at(name)), dir_fd=self.fd, onerror=again)


def _open(name: bytes, folder: int | None, flags: int) -> int:
    try:
        return os.open(name, flags, dir_fd=folder)
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.EMLINK):  # a link: Linux says ENOTDIR, others these
            raise NotADirectoryError(errno.ENOTDIR, "a link is in the way") from None
        raise


def _by_name(full: bytes) -> Place:
    st = os.lstat(full)
    if not stat.S_ISDIR(st.st_mode) or getattr(st, "st_reparse_tag", 0) == _JUNCTION:
        raise NotADirectoryError(errno.ENOTDIR, "a link is in the way")
    return Place(None, full)


def reach(top: bytes, rel: bytes = b"", *, listed: bool = False) -> Place:
    """The folder *rel* below *top*, open; *listed* when its names are wanted.

    FileNotFoundError when it isn't there; NotADirectoryError when a link or a
    file lies in its place or on the way, the top included.
    """
    parts = rel.split(b"/") if rel else []
    if WINDOWS:
        here = _by_name(top)
        for part in parts:
            here = _by_name(here.full + b"/" + part)
        return here
    fd = _open(top, None, _FOLDER if listed and not parts else _WAY)
    for i, part in enumerate(parts, 1):
        try:
            deeper = _open(part, fd, _FOLDER if listed and i == len(parts) else _WAY)
        finally:
            os.close(fd)
        fd = deeper
    return Place(fd, top + b"/" + rel if rel else top)


def split(path: bytes) -> tuple[bytes, bytes]:
    """The folder a path lies in, and its name."""
    folder, _, name = path.rpartition(b"/")
    return folder, name


def look_at(top: bytes, path: bytes) -> os.stat_result | None:
    """``lstat`` of one named path, "" for the top; None when nothing is there or a
    link leads away from it."""
    try:
        if not path:
            return os.lstat(top)
        folder, name = split(path)
        with reach(top, folder) as place:
            return place.lstat(name)
    except (FileNotFoundError, NotADirectoryError):
        return None


def owner_only(path: str | os.PathLike[str], flags: int) -> int:
    """Opens a file of the store's own; one that it makes is for this user alone."""
    return os.open(path, flags, 0o600)


def write_own(path: Path, data: bytes) -> None:
    """Write a file of the store's own."""
    with open(path, "wb", opener=owner_only) as out:
        out.write(data)


__all__ = ["WINDOWS", "Place", "look_at", "owner_only", "reach", "split", "write_own"]
