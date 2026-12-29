"""Stop ends a turn at once, even while the provider waits or retries (ERR2A-05).

Stop was checked only between chunks. A request that never answered, or a
retry's sleep, yielded none, so on default settings a stopped turn ran on
for 8 min 8 s and the cancelled request was sent three more times.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import time
from collections.abc import AsyncIterator

import pytest

from tests.machine_helpers import eventually
from tests.test_loop import make_config, start_loop, wait_for_turn
from tstd.abortable import call_until_abort, hang_up, until_abort
from tstd.mock import MockProvider, Script
from tstd.provider import (
    ChatCompletionRequest,
    Delta,
    ProviderError,
    RetryConfig,
    StreamChunk,
    aclose_stream,
    retry_stream,
)
from tstd.router import TierRouter
from tstd.session import Session


class HangingProvider(MockProvider):
    """The first brain call never answers; later calls are the script's."""

    def __init__(self) -> None:
        super().__init__(sequences={"test-brain": [Script(kind="stream", content="second turn")]})
        self.hung = 0
        self.cancelled = asyncio.Event()

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        if request.model == "test-brain" and self.hung == 0:
            self.hung += 1
            self.calls.append(request)
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
            return
        async for item in super().chat_completion_stream(request):
            yield item


class RetryingProvider(MockProvider):
    """A brain call that fails retryably and waits a minute before trying again."""

    def __init__(self) -> None:
        super().__init__(sequences={"test-brain": [Script(kind="stream", content="unused")]})
        self.opened = 0

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        if request.model != "test-brain":
            async for item in super().chat_completion_stream(request):
                yield item
            return

        async def attempt() -> AsyncIterator[StreamChunk | ProviderError]:
            self.opened += 1
            yield ProviderError(
                code="rate_limited", message="slow down", status_code=429, retryable=True
            )

        config = RetryConfig(max_retries=5, initial_delay=60.0, max_delay=60.0)
        async for item in retry_stream(attempt, config):
            yield item


async def _stop_after_start(session: Session, started: asyncio.Event | None = None) -> float:
    await asyncio.sleep(0.3)
    begun = time.monotonic()
    await session.stop_turn()
    return begun


async def test_stop_ends_a_hung_request_at_once() -> None:
    session = Session("/tmp/ws")
    provider = HangingProvider()
    runner = await start_loop(session, TierRouter(lead_turns=80), provider, make_config())
    try:
        await session.add_user_message("first question")
        begun = await _stop_after_start(session)
        first = await asyncio.wait_for(wait_for_turn(session, 1), 5)
        assert time.monotonic() - begun < 2.0
        assert first.error_code == "stopped"
        await asyncio.wait_for(provider.cancelled.wait(), 2)  # the request itself was cut
        await session.add_user_message("next")
        second = await asyncio.wait_for(wait_for_turn(session, 2), 5)
        assert second.failed is False
    finally:
        await runner.cancel()


async def test_stop_during_a_retry_wait_sends_nothing_more() -> None:
    session = Session("/tmp/ws")
    provider = RetryingProvider()
    runner = await start_loop(session, TierRouter(lead_turns=80), provider, make_config())
    try:
        await session.add_user_message("first question")
        begun = await _stop_after_start(session)
        first = await asyncio.wait_for(wait_for_turn(session, 1), 5)
        assert time.monotonic() - begun < 2.0
        assert first.error_code == "stopped"
        await asyncio.sleep(0.3)
        assert provider.opened == 1  # the request was not sent again
    finally:
        await runner.cancel()


async def test_cancel_ends_a_hung_request_too() -> None:
    session = Session("/tmp/ws")
    provider = HangingProvider()
    runner = await start_loop(session, TierRouter(lead_turns=80), provider, make_config())
    try:
        await session.add_user_message("first question")
        await asyncio.sleep(0.3)
        await session.cancel()
        await asyncio.wait_for(provider.cancelled.wait(), 3)
    finally:
        await runner.cancel()


async def _steps(count: int) -> None:
    for _ in range(count):
        await asyncio.sleep(0)


class _Connection:
    """A reply that has said one piece; hanging up takes a few steps, as over a socket."""

    def __init__(self) -> None:
        self.open = False
        self.begun = asyncio.Event()

    async def pieces(self) -> AsyncIterator[str]:
        self.open = True
        self.begun.set()
        try:
            yield "one"
            await asyncio.sleep(3600)
        finally:
            await _steps(4)
            self.open = False


class _MidAnswerProvider(MockProvider):
    """Says one piece of its answer, then nothing more."""

    def __init__(self) -> None:
        super().__init__()
        self.connection = _Connection()

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        pieces = self.connection.pieces()
        try:
            async for text in pieces:
                yield StreamChunk(id="r", delta=Delta(content=text))
        finally:
            await aclose_stream(pieces)


async def test_cancel_in_the_middle_of_an_answer_closes_the_request(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TD-5569: the runner's own cancel can reach the loop before the session's signal."""
    session = Session("/tmp/ws")
    provider = _MidAnswerProvider()
    runner = await start_loop(session, TierRouter(lead_turns=80), provider, make_config())
    await session.add_user_message("first question")
    await eventually(
        lambda: any(event.type == "assistant_delta" for event in session.event_log.all_events)
    )
    assert provider.connection.open
    await asyncio.wait_for(runner.cancel(), 3)
    assert not provider.connection.open
    assert session.state == "cancelled"
    assert "session loop failed" not in caplog.text


async def _read_until_cancelled(session: Session, connection: _Connection, busy: bool) -> None:
    stream = connection.pieces()
    try:
        async for _piece in until_abort(stream, session):
            if busy:
                await asyncio.sleep(3600)
    finally:
        await hang_up(stream)


@pytest.mark.parametrize("first", ["signal", "cancel"])
@pytest.mark.parametrize("busy", [False, True], ids=["waiting", "between two pieces"])
async def test_a_further_cancel_does_not_break_the_hanging_up_off(busy: bool, first: str) -> None:
    """TD-5569: at any moment around a piece, and a second and third cancel (other windows)."""
    for at, second, third in itertools.product((*range(8), 20), range(8), range(4)):
        session, connection = Session("/tmp/ws"), _Connection()
        task = asyncio.create_task(_read_until_cancelled(session, connection, busy))
        await connection.begun.wait()
        await _steps(at)
        if first == "signal":
            session._cancel_event.set()
        else:
            task.cancel()
        for wait in (second, third):
            await _steps(wait)
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        assert not connection.open, (at, second, third)


async def _three_pieces() -> AsyncIterator[int]:
    for piece in range(3):
        await asyncio.sleep(0)
        yield piece


async def _side_call() -> str:
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    return "ok"


@pytest.mark.parametrize("way", ["a reply", "a side call"])
async def test_a_cancel_while_the_wait_winds_up_is_not_lost(way: str) -> None:
    """TD-5606: it was dropped at 3 of these moments, and the task went on as if nobody
    had cancelled it."""
    session = Session("/tmp/ws")
    went_on: list[int] = []

    async def chat() -> None:
        if way == "a reply":
            async for _piece in until_abort(_three_pieces(), session):
                pass
        else:
            assert await call_until_abort(_side_call(), session) == "ok"
        went_on.append(1)
        await asyncio.sleep(0.02)
        went_on.append(2)

    tried = 0
    for at in range(40):
        went_on.clear()
        task = asyncio.create_task(chat())
        await _steps(at)
        if went_on:
            break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not went_on, at
        tried += 1
    assert tried > 5
