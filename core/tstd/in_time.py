"""One bounded wait for the whole engine (TD-5571).

Python 3.11's own ``wait_for`` loses a cancel that lands just as the work ends: the caller gets
the result and goes on, so a Stop did nothing. ``asyncio.timeout`` keeps it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import TypeVar

T = TypeVar("T")


async def in_time(work: Awaitable[T], timeout: float | None) -> T:  # noqa: ASYNC109 - it is the bound
    """What *work* gives, or ``TimeoutError`` when it takes longer than *timeout* seconds.

    *work* is cancelled then, and when the caller is. It runs in the caller's own task, not in
    one of its own as with ``wait_for``. So a cancel that *work* takes for itself, while it clears
    up, is raised here: it was the caller's.
    """
    task = asyncio.current_task()
    cancels = task.cancelling() if task is not None else 0
    async with asyncio.timeout(timeout):
        result = await work
    if task is not None and task.cancelling() > cancels:
        raise asyncio.CancelledError
    return result
