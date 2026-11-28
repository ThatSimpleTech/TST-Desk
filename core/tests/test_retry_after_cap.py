"""ERR2A-06: a Retry-After past max_delay fails the call at once and says how long."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator

import pytest

from tstd.provider import (
    ChatCompletionResponse,
    ProviderError,
    RetryConfig,
    StreamChunk,
    retry_call,
    retry_stream,
)

CONFIG = RetryConfig(max_retries=3, initial_delay=0.001, max_delay=60.0, jitter_factor=0.0)


def _limited(retry_after: float) -> ProviderError:
    return ProviderError(
        code="rate_limited",
        message="slow down",
        status_code=429,
        retryable=True,
        retry_after=retry_after,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("wait", "words"), [(600, "10 minutes"), (86400, "about 24 hours")])
async def test_a_long_wait_is_refused_at_once(wait: float, words: str) -> None:
    calls = 0

    async def call() -> ChatCompletionResponse | ProviderError:
        nonlocal calls
        calls += 1
        return _limited(wait)

    started = time.monotonic()
    result = await retry_call(call, CONFIG)
    assert time.monotonic() - started < 1
    assert calls == 1
    assert isinstance(result, ProviderError)
    assert result.code == "asked_to_wait"
    assert result.retryable is False
    assert words in result.message
    assert "until " in result.message


@pytest.mark.asyncio
async def test_a_stream_refuses_a_long_wait_too() -> None:
    opened = 0

    async def stream() -> AsyncIterator[StreamChunk | ProviderError]:
        nonlocal opened
        opened += 1
        yield _limited(600)

    items = [item async for item in retry_stream(stream, CONFIG)]
    assert opened == 1
    assert len(items) == 1
    assert isinstance(items[0], ProviderError)
    assert items[0].code == "asked_to_wait"


@pytest.mark.asyncio
async def test_a_short_wait_is_still_honoured_and_retried() -> None:
    answers: list[ChatCompletionResponse | ProviderError] = [_limited(0.01)]

    async def call() -> ChatCompletionResponse | ProviderError:
        if answers:
            return answers.pop()
        return ProviderError(code="done", message="second try reached", status_code=500)

    result = await retry_call(call, CONFIG)
    assert isinstance(result, ProviderError)
    assert result.code == "done"
