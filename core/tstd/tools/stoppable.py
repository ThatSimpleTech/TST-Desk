"""Blocking file work that ends when the turn is stopped.

``fs_grep`` and ``fs_list`` walk folders in a worker thread. A thread cannot
be cancelled, only told, so the work gets an event to look at between steps
while the tool's result comes back at once.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable


async def run_stoppable(
    session: object, work: Callable[[threading.Event], str], stopped: str
) -> str:
    """Run *work* in a thread; return *stopped* at once if the turn is stopped first."""
    stop = threading.Event()
    running = asyncio.ensure_future(asyncio.to_thread(work, stop))
    try:
        wait_for_abort = getattr(session, "wait_for_turn_abort", None)
        if wait_for_abort is None:
            return await running
        abort = asyncio.ensure_future(wait_for_abort())
        try:
            await asyncio.wait({running, abort}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            abort.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await abort
        return running.result() if running.done() else stopped
    finally:
        # Also on cancellation: the thread ends at its next look.
        stop.set()
