"""Putting files back on the disk, for the undo store (TD-5585).

A file is written beside its place under a name of its own and then renamed
over it, so a kill leaves the old file or the new one, never half of one. The
way to a file is walked folder by folder and never through a link: a command
may have put a link where a folder was, and what lies behind it is not the
project's.

Nothing that isn't meant is taken away: a folder goes only when it is empty,
and a file that changed since it was last looked at stays (:class:`Changed`).
"""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import stat
from collections.abc import Callable

from .undo_scan import HALF, UNSURE, WINDOWS, look_at, stamp_of


class InTheWay(OSError):
    """A folder that isn't empty, or a file or link where a folder must be."""


class Changed(Exception):
    """The file is not as the last look found it."""


def _check(top: bytes, path: bytes, stamp: str | None) -> os.stat_result | None:
    st = look_at(top, path)
    if st is None:
        if stamp is not None:
            raise Changed
        return None
    if stat.S_ISDIR(st.st_mode):
        return st
    if stamp is None or (stamp and not _still(stamp, st)):
        raise Changed
    return st


def _still(stamp: str, st: os.stat_result) -> bool:
    """The change time is left out: a second name for the file, made or dropped, moves it."""
    was, now = stamp.removeprefix(UNSURE).split(":"), stamp_of(st).split(":")
    return was[:2] == now[:2] and was[3:] == now[3:]


def remove(top: bytes, path: bytes, stamp: str | None) -> None:
    """Take the file or link at *path* away, if it still is the one with *stamp*.

    An empty stamp stands for a file that could not be read: it has none.
    """
    st = _check(top, path, stamp)
    if st is None:
        return
    if stat.S_ISDIR(st.st_mode):
        raise InTheWay("a folder is in the way")
    full = top + b"/" + path
    if WINDOWS and not st.st_mode & stat.S_IWRITE:  # Windows keeps a read-only file
        os.chmod(full, stat.S_IWRITE)
    os.unlink(full)


def remove_folder(top: bytes, path: bytes) -> bool:
    """Take the folder at *path* away if it is empty."""
    st = look_at(top, path)
    if st is None or not stat.S_ISDIR(st.st_mode):
        return False
    try:
        os.rmdir(top + b"/" + path)
    except OSError:
        return False
    return True


def remove_tree(top: bytes, path: bytes) -> None:
    """Take the folder at *path* away with all that is in it: only for what is kept elsewhere."""
    st = look_at(top, path)
    if st is None or not stat.S_ISDIR(st.st_mode):
        return

    def again(remove: Callable[[str], object], name: str, _error: object) -> None:
        with contextlib.suppress(OSError):  # Windows keeps read-only files, as git's objects are
            os.chmod(name, stat.S_IRWXU)
            remove(name)

    shutil.rmtree(os.fsdecode(top + b"/" + path), onerror=again)


def make_folder(top: bytes, path: bytes, mode_of: Callable[[bytes], int | None]) -> None:
    """The folder *path* and those above it, each with the rights it had."""
    here, rel = top, b""
    for part in path.split(b"/") if path else ():
        here, rel = here + b"/" + part, rel + b"/" + part if rel else part
        try:
            st = os.lstat(here)
        except FileNotFoundError:
            os.mkdir(here)
            mode = mode_of(rel)
            set_rights(top, rel, None if mode is None else mode | stat.S_IRWXU)
            continue
        if not stat.S_ISDIR(st.st_mode):
            raise InTheWay(f"{os.fsdecode(rel)} is not a folder")


def set_mode(top: bytes, path: bytes, stamp: str, mode: int) -> None:
    """Give a file its older rights, if it still is the one with *stamp*."""
    st = _check(top, path, stamp)
    if st is None or not stat.S_ISREG(st.st_mode):
        raise Changed
    os.chmod(top + b"/" + path, mode)


def set_rights(top: bytes, path: bytes, mode: int | None) -> None:
    """Give the folder at *path* the rights it had. Windows has none for folders."""
    st = look_at(top, path)
    if st is not None and stat.S_ISDIR(st.st_mode) and mode is not None and not WINDOWS:
        os.chmod(top + b"/" + path, mode)


def put(
    top: bytes,
    path: bytes,
    stamp: str | None,
    fill: Callable[[bytes], bool],
    mode: int | None,
) -> bool:
    """Have *fill* write the file at *path*, if what lies there still has *stamp*.

    *fill* gets the name of a file that isn't there yet, and says whether it
    could. Its folder must be there.
    """
    parent, _, name = path.rpartition(b"/")
    folder = top + b"/" + parent if parent else top
    half = folder + b"/" + HALF + secrets.token_hex(6).encode()
    try:
        if not fill(half):
            return False
        if mode is not None and not os.path.islink(half):
            os.chmod(half, mode)
        st = _check(top, path, stamp)
        if st is not None and stat.S_ISDIR(st.st_mode):
            try:
                os.rmdir(top + b"/" + path)
            except OSError:
                raise InTheWay("a folder that isn't empty is in the way") from None
        elif st is not None and WINDOWS and not st.st_mode & stat.S_IWRITE:
            os.chmod(top + b"/" + path, stat.S_IWRITE)
        os.replace(half, folder + b"/" + name)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(half)
    return True


def write_bytes(data: bytes) -> Callable[[bytes], bool]:
    def fill(target: bytes) -> bool:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(target, flags, 0o600), "wb") as out:
            out.write(data)
        return True

    return fill


def write_link(text: bytes) -> Callable[[bytes], bool]:
    def fill(target: bytes) -> bool:
        os.symlink(text, target)
        return True

    return fill


__all__ = [
    "Changed",
    "InTheWay",
    "make_folder",
    "put",
    "remove",
    "remove_folder",
    "remove_tree",
    "set_mode",
    "set_rights",
    "write_bytes",
    "write_link",
]
