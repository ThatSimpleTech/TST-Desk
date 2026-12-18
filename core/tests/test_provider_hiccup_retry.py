"""Provider hiccups that ended long runs are retried before any output (TD-5476).

A long benchmark run ended after one Cloudflare 520 page that was never
retried. Another provider sometimes answers a 400 saying the thinking must
be passed back, then takes the same request unchanged on the next send.
Both are now resent under ``provider_retry`` with the usual backoff, on the
streaming and non-streaming paths, before output only. Any other 400 is
still the request's fault and is sent once.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

import httpx
import pytest

from tstd.provider import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    ProviderClient,
    ProviderError,
    RetryConfig,
    StreamChunk,
)

BASE = "http://127.0.0.1:9/v1"
RETRY = RetryConfig(max_retries=5, initial_delay=0.001, max_delay=0.01, jitter_factor=0.0)

FLAKY = "The `reasoning_content` in the thinking mode must be passed back to the API."

CLOUDFLARE_520 = (
    "<!DOCTYPE html><html><head><title>example.com | 520: Web server is returning an "
    "unknown error</title></head><body>Cloudflare</body></html>"
)


def _error(status: int, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message, "type": "invalid_request"}})


def _cloudflare(status: int = 520) -> httpx.Response:
    return httpx.Response(status, text=CLOUDFLARE_520, headers={"content-type": "text/html"})


def _answer(stream: bool) -> httpx.Response:
    if not stream:
        return httpx.Response(
            200,
            json={
                "id": "c1",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )
    chunk = {
        "id": "c1",
        "choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}],
    }
    body = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n"
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


class _Provider:
    """Answers each request with the next scripted response; keeps the bodies."""

    def __init__(self, *responses: httpx.Response) -> None:
        self._responses: Iterator[httpx.Response] = iter(responses)
        self.bodies: list[bytes] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(request.content)
        return next(self._responses)

    def client(self) -> ProviderClient:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self))
        return ProviderClient(BASE, None, client=http, retry_config=RETRY)


def _request() -> ChatCompletionRequest:
    return ChatCompletionRequest(model="m", messages=[ChatMessage(role="user", content="hi")])


async def _send(
    provider: _Provider, *, stream: bool
) -> ChatCompletionResponse | ProviderError | list[StreamChunk]:
    client = provider.client()
    if not stream:
        return await client.chat_completion(_request())
    chunks: list[StreamChunk] = []
    async for item in client.chat_completion_stream(_request()):
        if isinstance(item, ProviderError):
            return item
        chunks.append(item)
    return chunks


def _parse(response: httpx.Response) -> ProviderError:
    client = ProviderClient(BASE, None)
    response.request = httpx.Request("POST", f"{BASE}/chat/completions")
    return client._parse_error(response)


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (408, "timeout"),
        (520, "provider_unavailable"),
        (521, "provider_unavailable"),
        (522, "provider_unavailable"),
        (523, "provider_unavailable"),
        (524, "provider_unavailable"),
    ],
)
def test_cloudflare_pages_and_408_are_retryable(status: int, code: str) -> None:
    parsed = _parse(_cloudflare(status))
    assert parsed.code == code
    assert parsed.retryable is True
    assert f"HTTP {status}" in parsed.message


def test_the_thinking_400_is_retryable() -> None:
    parsed = _parse(_error(400, FLAKY))
    assert parsed.code == "bad_request"
    assert parsed.retryable is True


def test_the_thinking_400_as_plain_text_is_retryable() -> None:
    parsed = _parse(httpx.Response(400, text=f"Error: {FLAKY}"))
    assert parsed.retryable is True


@pytest.mark.parametrize(
    "message",
    [
        "Unsupported parameter: temperature",
        "reasoning_content is not supported for this model",
        "Invalid value for reasoning_content",
    ],
)
def test_any_other_400_is_not_retryable(message: str) -> None:
    assert _parse(_error(400, message)).retryable is False


def test_the_thinking_words_on_another_status_change_nothing() -> None:
    # Narrow: only the 400 is resent. A 422 with the same words is not.
    assert _parse(_error(422, FLAKY)).retryable is False


@pytest.mark.parametrize("stream", [False, True])
async def test_a_520_then_the_thinking_400_then_an_answer(stream: bool) -> None:
    provider = _Provider(_cloudflare(), _error(400, FLAKY), _error(400, FLAKY), _answer(stream))
    result = await _send(provider, stream=stream)
    if stream:
        assert isinstance(result, list)
        assert "".join(c.delta.content or "" for c in result) == "ok"
    else:
        assert isinstance(result, ChatCompletionResponse)
        assert result.message.content == "ok"
    assert len(provider.bodies) == 4
    # Resent unchanged.
    assert len(set(provider.bodies)) == 1


@pytest.mark.parametrize("stream", [False, True])
async def test_the_thinking_400_gives_up_after_provider_retry(stream: bool) -> None:
    provider = _Provider(*[_error(400, FLAKY) for _ in range(RETRY.max_retries + 1)])
    result = await _send(provider, stream=stream)
    assert isinstance(result, ProviderError)
    assert result.code == "bad_request"
    assert FLAKY in result.message
    assert len(provider.bodies) == RETRY.max_retries + 1


@pytest.mark.parametrize("stream", [False, True])
async def test_another_400_is_sent_once(stream: bool) -> None:
    provider = _Provider(_error(400, "Unsupported parameter: temperature"), _answer(stream))
    result = await _send(provider, stream=stream)
    assert isinstance(result, ProviderError)
    assert result.retryable is False
    assert len(provider.bodies) == 1


def _inband(status: int, message: str, *, after_output: bool) -> ProviderError:
    client = ProviderClient(BASE, None)
    response = httpx.Response(200, request=httpx.Request("POST", f"{BASE}/chat/completions"))
    raw = json.dumps({"error": {"message": message, "code": status}})
    return client._inband_stream_error(response, raw, status, after_output)


def test_the_thinking_400_in_the_stream_before_output_is_retried() -> None:
    error = _inband(400, FLAKY, after_output=False)
    assert error.retryable is True


def test_the_thinking_400_after_output_is_never_resent() -> None:
    error = _inband(400, FLAKY, after_output=True)
    assert error.code == "stream_interrupted"
    assert error.retryable is False
    assert error.resendable is False
    assert error.endpoint_failed is False


def test_a_520_after_output_is_still_the_endpoints_failure() -> None:
    error = _inband(520, "origin error", after_output=True)
    assert error.retryable is False
    assert error.endpoint_failed is True
