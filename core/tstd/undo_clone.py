"""Single files for the undo store: a clone, a second name, and which file it is (TD-5585)."""

from __future__ import annotations

import contextlib
import ctypes
import os
import sys

from .undo_place import WINDOWS

if sys.platform != "win32":
    import fcntl

#: Linux ``FICLONE``: share the blocks of another file (btrfs, xfs, bcachefs).
_FICLONE = 0x40049409
#: Linux ``FS_IOC_GETVERSION``: which file it is that has this number now.
_GETVERSION = 0x80087601


def clone(source: bytes, target: bytes) -> bool:
    """Make *target* a clone of *source*, or leave nothing and say False."""
    if sys.platform == "darwin":
        made = ctypes.CDLL(None, use_errno=True).clonefile
        made.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
        made.restype = ctypes.c_int
        return bool(made(source, target, 1) == 0)  # 1: a link is not followed
    if sys.platform != "linux":
        return False
    src = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        dst = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            fcntl.ioctl(dst, _FICLONE, src)
        except OSError:
            os.unlink(target)
            return False
        finally:
            os.close(dst)
    finally:
        os.close(src)
    return True


def second_name(source: bytes, target: bytes) -> None:
    """A hard link. One to a link is not wanted; Windows knows no difference to ask for."""
    if WINDOWS:
        os.link(source, target)
    else:
        os.link(source, target, follow_symlinks=False)


def ino_of(st: os.stat_result) -> str:
    """Which file this is, whatever its name; empty where the disk doesn't say."""
    return f"{st.st_dev}:{st.st_ino}" if st.st_ino else ""


def sure_of(fd: int) -> str:
    """What tells the open file from a later one that the disk gave the same number.

    Linux keeps a generation for each number, macOS the time of birth. Where
    neither is to be had, it is the change time: that moves at a new name too.
    """
    if sys.platform == "linux":
        with contextlib.suppress(OSError):
            return "g" + fcntl.ioctl(fd, _GETVERSION, bytes(8)).hex()
    st = os.fstat(fd)
    born = getattr(st, "st_birthtime", None)
    return f"b{born}" if born is not None else f"c{st.st_ctime_ns}"


def open_file(path: bytes) -> int:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    return os.open(path, flags)


def sure_at(path: bytes) -> str:
    try:
        fd = open_file(path)
    except OSError:
        return ""
    try:
        return sure_of(fd)
    finally:
        os.close(fd)


__all__ = ["clone", "ino_of", "open_file", "second_name", "sure_at", "sure_of"]
