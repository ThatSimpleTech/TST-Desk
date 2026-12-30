"""Exchanging two names in a folder at once, where the system can (TD-5585).

Between a look at a file and the writing over it somebody may save it. An
exchange loses nothing: what lay there has the other name afterwards, and can
be looked at then. Linux and macOS have it, on the usual disks.
"""

from __future__ import annotations

import ctypes
import errno
import os
import sys
from collections.abc import Callable
from functools import cache

#: What a system or a disk says that doesn't have it.
_NOT_THERE = {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}
#: By system: the call, its flag for an exchange, and the one for "only where nothing is".
_CALLS = {"linux": ("renameat2", 2, 1), "darwin": ("renameatx_np", 2, 4)}

_Rename = Callable[[int, bytes, int, bytes, int], int]


@cache
def _call() -> tuple[_Rename, int, int] | None:
    name, exchange, only_new = _CALLS.get(sys.platform, ("", 0, 0))
    if not name:
        return None
    try:
        call = getattr(ctypes.CDLL(None, use_errno=True), name)
    except (OSError, AttributeError):
        return None
    call.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    call.restype = ctypes.c_int
    return call, exchange, only_new


def _rename(fd: int | None, name: bytes, into: int | None, to: bytes, *, exchange: bool) -> bool:
    found = _call()
    if fd is None or into is None or found is None:
        return False
    call, swaps, only_new = found
    if call(fd, name, into, to, swaps if exchange else only_new) == 0:
        return True
    code = ctypes.get_errno()
    if code in _NOT_THERE:
        return False
    raise OSError(code, os.strerror(code), os.fsdecode(to))


def swap(fd: int | None, name: bytes, other: bytes) -> bool:
    """Exchange what *name* and *other* stand for in the folder *fd*. False: it can't here."""
    return _rename(fd, name, fd, other, exchange=True)


def move_where_nothing_is(fd: int | None, name: bytes, into: int | None, to: bytes) -> bool:
    """Give *name* the name *to* in the folder *into*; FileExistsError when that is taken.
    False: it can't here."""
    return _rename(fd, name, into, to, exchange=False)


__all__ = ["move_where_nothing_is", "swap"]
