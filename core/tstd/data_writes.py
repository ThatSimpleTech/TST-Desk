"""Writes into the daemon's data folder that the stop waits out.

The stop cancels every chat's loop and the daemon's background tasks.
Cancelling an ``await asyncio.to_thread(...)`` does not stop the thread: it
carries on writing, unobserved, after ``Daemon.run`` has returned, into a
folder its caller may already be removing (a test's temporary data folder
raised ``Directory not empty``) or beside a store being closed.

A write that can be reached from a cancelled loop or task goes through
:func:`write_off_loop` (or :func:`tracked` for a coroutine that holds a lock
across its threads). Its caller still sees the cancel at once; the write
itself runs to its end, and the stop waits for every such write with
:func:`settle_data_writes` before it closes the stores.
"""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import Callable, Coroutine
from typing import Any, ParamSpec, TypeVar

_P = ParamSpec("_P")
_T = TypeVar("_T")

# Per event loop: an in-process daemon (tests, embedders) runs on its
# caller's loop, and a later loop must not wait on an earlier one's tasks.
_in_flight: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, set[asyncio.Task[Any]]] = (
    weakref.WeakKeyDictionary()
)


def _retrieve(task: asyncio.Task[Any]) -> None:
    # A write whose caller was cancelled has no one left to read its error;
    # reading it here keeps "exception was never retrieved" out of the log.
    # The shielded caller, when there is one, still gets the error.
    if not task.cancelled():
        task.exception()


def start_tracked(work: Coroutine[Any, Any, _T]) -> asyncio.Task[_T]:
    """Start *work* as a task of its own, which the stop waits for."""
    task = asyncio.ensure_future(work)
    writes = _in_flight.setdefault(asyncio.get_running_loop(), set())
    writes.add(task)
    task.add_done_callback(writes.discard)
    task.add_done_callback(_retrieve)
    return task


async def tracked(work: Coroutine[Any, Any, _T]) -> _T:
    """Await *work* as its own task, which a cancel of the caller does not stop."""
    return await asyncio.shield(start_tracked(work))


async def write_off_loop(func: Callable[_P, _T], /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
    """``asyncio.to_thread(func, ...)`` for a write into the data folder."""
    return await tracked(asyncio.to_thread(func, *args, **kwargs))


async def settle_data_writes() -> None:
    """Wait for every tracked write on this loop, including ones started meanwhile."""
    writes = _in_flight.get(asyncio.get_running_loop())
    while writes and (pending := [task for task in writes if not task.done()]):
        await asyncio.gather(*pending, return_exceptions=True)
