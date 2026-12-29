"""A model stream that Stop and Cancel end at once (ERR2A-05).

The loop checked Stop only between chunks. While the provider waited on a
request that never answered, or slept between retries, no chunk came, so
nothing looked: on default settings a stopped turn ran on for eight minutes,
and the cancelled request was sent again three times. ``until_abort`` waits
for each chunk and for the session's own abort signal together; when Stop or
Cancel lands first, the pending wait is cancelled, which cancels whatever the
provider was waiting on (the request or the retry sleep), and the stream is
closed, which hangs up the connection.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable
from typing import Any, Protocol, TypeVar

T = TypeVar("T")


class Abortable(Protocol):
    async def wait_for_turn_abort(self) -> None: ...


async def over(work: asyncio.Future[Any]) -> None:
    """Wait until *work* is over, and hand no cancel on to it.

    Awaited directly, a request that is hanging up gets every further cancel
    too (a second window's). That broke the hanging up off, and the connection
    stayed open (TD-5569). A cancel that came meanwhile is raised at the end;
    what *work* raised is for the caller to look at.
    """
    again: asyncio.CancelledError | None = None
    while not work.done():
        try:
            await asyncio.wait({work})
        except asyncio.CancelledError as e:
            again = e
    if not work.cancelled():
        work.exception()  # read, or asyncio logs that nobody did
    if again is not None:
        raise again


async def hang_up(stream: object) -> None:
    """Close *stream* now, if it can be closed (an async generator can), to the end."""
    close = getattr(stream, "aclose", None)
    if close is not None:
        closing = asyncio.ensure_future(close())
        await over(closing)
        closing.result()


async def until_abort(stream: AsyncIterator[T], session: Abortable) -> AsyncIterator[T]:
    """Yield *stream*'s items until it ends or the session's turn is aborted."""
    aborted = asyncio.ensure_future(session.wait_for_turn_abort())
    item: asyncio.Future[T] | None = None
    missed: asyncio.CancelledError | None = None
    try:
        while True:
            item = asyncio.ensure_future(anext(stream))
            done, _ = await asyncio.wait({item, aborted}, return_when=asyncio.FIRST_COMPLETED)
            if item not in done:
                return
            try:
                value = item.result()
            except StopAsyncIteration:
                return
            yield value
    finally:
        # The wait for the next item too: Cancel may reach this task before the
        # session's signal does (two windows that cancel at once). Left running,
        # it kept the request open until the next piece, and the stream could
        # not be closed over it: "session loop failed" (TD-5569).
        for wait in (item, aborted):
            if wait is not None:
                wait.cancel()
                # A cancel here is this task's own. Dropped, the task went on as
                # if nobody had cancelled it (TD-5606); raised at once, the
                # request would stay open.
                try:
                    await over(wait)
                except asyncio.CancelledError as e:
                    missed = e
        with contextlib.suppress(Exception):
            await hang_up(stream)
        if missed is not None:
            raise missed


class TurnAborted(RuntimeError):
    """Stop or Cancel landed while a side call of the turn was waiting."""


async def call_until_abort(call: Awaitable[T], session: Abortable) -> T:
    """Await *call*, or cancel it and raise ``TurnAborted`` when the turn is stopped.

    The audit of ERR2A-05: the reply stream was raced against Stop, but the
    turn's other model calls were not. A compaction summary or a worker
    verdict against a server that never answered held a stopped turn for
    the call's whole timeout. A subclass of ``RuntimeError``, so a caller
    that already treats a failed side call as failed handles it unchanged.
    """
    work = asyncio.ensure_future(call)
    aborted = asyncio.ensure_future(session.wait_for_turn_abort())
    try:
        done, _ = await asyncio.wait({work, aborted}, return_when=asyncio.FIRST_COMPLETED)
        if work in done:
            return work.result()
        raise TurnAborted("the turn was stopped while this call was waiting")
    finally:
        missed: asyncio.CancelledError | None = None
        for task in (work, aborted):
            task.cancel()
            try:
                await over(task)
            except asyncio.CancelledError as e:  # this task's own, raised below (TD-5606)
                missed = e
        if missed is not None:
            raise missed
