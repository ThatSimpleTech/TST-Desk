"""Memory the engine is done with goes back to the system (TD-5572).

What a start, a chat that is opened and a turn need for a moment, Python frees
again. The C library keeps it for the next time: glibc hands back only what
lies at the end of its heap, and each thread that ever needed memory has a
heap of its own. The engine then looks as large as its busiest moment for the
rest of the day.
"""

from __future__ import annotations

import asyncio
import ctypes
import sys
from functools import cache
from typing import Any

#: ``M_ARENA_MAX`` of glibc's malloc.h.
_ARENA_MAX = -8
#: How long after the last piece of work: it is rarely the last one.
_QUIET_SECONDS = 2.0


@cache
def _glibc() -> Any:
    """The C library if it is glibc, which alone has both functions; else None."""
    if sys.platform != "linux":
        return None
    try:
        library = ctypes.CDLL(None)
        return library if library.malloc_trim and library.mallopt else None
    except (AttributeError, OSError):
        return None


def share_heaps() -> None:
    """Two heaps for all threads, not one for each. Before the first thread starts."""
    if (glibc := _glibc()) is not None:
        glibc.mallopt(_ARENA_MAX, 2)


def give_back() -> None:
    """Hand the freed memory back now: a few milliseconds, without Python's lock."""
    if (glibc := _glibc()) is not None:
        glibc.malloc_trim(0)


class MemoryBack:
    """Gives memory back when work has just ended and no more has come."""

    def __init__(self) -> None:
        self._timer: asyncio.TimerHandle | None = None

    def soon(self) -> None:
        """Something large is done: a start, a chat read from disk, a turn."""
        self.stop()
        loop = asyncio.get_running_loop()
        self._timer = loop.call_later(_QUIET_SECONDS, loop.run_in_executor, None, give_back)

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
