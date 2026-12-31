"""Single files for the undo store: a clone, a second name, a copy, and which it is (TD-5585)."""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import os
import sys
from collections.abc import Callable
from pathlib import Path

from .undo_place import WINDOWS, owner_only
from .undo_scan import push_out

if sys.platform != "win32":
    import fcntl

#: Linux ``FICLONE``: share the blocks of another file (btrfs, xfs, bcachefs).
_FICLONE = 0x40049409
#: Linux ``FS_IOC_GETVERSION``: which file it is that has this number now.
_GETVERSION = 0x80087601

_CHUNK = 1 << 20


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


def equal(a: Path, b: Path) -> bool:
    with open(a, "rb") as one, open(b, "rb") as two:
        while (piece := one.read(_CHUNK)) == two.read(_CHUNK):
            if not piece:
                return True
    return False


def same_state(a: os.stat_result, b: os.stat_result) -> bool:
    return (a.st_size, a.st_mtime_ns) == (b.st_size, b.st_mtime_ns)


def _new_owner_only(path: str | os.PathLike[str], flags: int) -> int:
    """Create a brand-new owner-only file, never following an existing link."""
    return owner_only(path, flags | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0))


def full_copy(
    source: bytes, target: Path, st: os.stat_result, stopped: Callable[[], bool]
) -> bytes | None:
    """Copy *source* byte for byte and return the hash; None when it isn't *st* any more.

    Nothing is left of a copy that failed or was stopped. Never follows an existing link at
    *target*.
    """
    hashed = hashlib.blake2b(digest_size=20)
    fd = open_file(source)
    created = False
    try:
        push_out(fd)
        with open(target, "wb", buffering=0, opener=_new_owner_only) as out:
            created = True
            while chunk := os.read(fd, _CHUNK):
                if stopped():
                    break
                hashed.update(chunk)
                view = memoryview(chunk)
                while view:
                    view = view[out.write(view) :]
            else:
                if same_state(os.fstat(fd), st):
                    if hasattr(os, "fchmod"):
                        os.fchmod(out.fileno(), 0o600)
                    else:
                        os.chmod(target, 0o600)
                    if os.utime in os.supports_fd:
                        os.utime(out.fileno(), ns=(st.st_atime_ns, st.st_mtime_ns))
                    else:
                        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
                    return hashed.digest()
    except BaseException:
        if created:
            with contextlib.suppress(OSError):
                os.unlink(target)
        raise
    finally:
        os.close(fd)
    if created:
        with contextlib.suppress(OSError):
            os.unlink(target)
    return None


__all__ = [
    "clone",
    "equal",
    "full_copy",
    "ino_of",
    "open_file",
    "same_state",
    "second_name",
    "sure_at",
    "sure_of",
]
