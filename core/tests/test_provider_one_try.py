"""What server_wait.py asks of the provider client: one request, and what became of it."""

from __future__ import annotations

import json

import httpx
import pytest

from tstd.provider import (
    ChatCompletionRequest,
    ChatMessage,
    ProviderClient,
    ProviderError,
    RetryConfig,
)

RETRY = RetryConfig(max_retries=3, initial_delay=0.001, max_delay=0.01, jitter_factor=0.0)

_HALF = {"id": "c1", "choices": [{"index": 0, "delta": {"content": "half"}, "finish_reason": None}]}


def _stream(text: str) -> httpx.Response:
    return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})


async def _ask(reply: httpx.Response | Exception, *, one_try: bool) -> tuple[ProviderError, int]:
    """The error a request ends with, and how often it was sent."""
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(
            reply.status_code, content=reply.content, headers={"content-type": "text/event-stream"}
        )

    client = ProviderClient(
        "http://127.0.0.1:9/v1",
        None,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        retry_config=RETRY,
    )
    request = ChatCompletionRequest(
        model="m", messages=[ChatMessage(role="user", content="hi")], one_try=one_try
    )
    errors = [
        e async for e in client.chat_completion_stream(request) if isinstance(e, ProviderError)
    ]
    assert b"one_try" not in sent[0].content
    return errors[-1], len(sent)


@pytest.mark.parametrize(
    "reply",
    [httpx.ConnectError("refused"), httpx.Response(503, text="busy"), httpx.Response(500)],
    ids=["refused", "503", "500"],
)
async def test_one_try_is_one_request(reply: httpx.Response | Exception) -> None:
    assert (await _ask(reply, one_try=True))[1] == 1
    assert (await _ask(reply, one_try=False))[1] == 1 + RETRY.max_retries


@pytest.mark.parametrize(
    ("reply", "taken"),
    [
        (httpx.ConnectError("refused"), False),
        (httpx.ConnectTimeout("slow"), False),
        (httpx.Response(429, text="slow down"), False),
        (httpx.Response(500, text="broken"), False),  # the second in a row counts, in ServerWait
        (httpx.Response(503, text="busy"), False),
        (httpx.Response(504, text="too slow"), True),
        (httpx.ReadTimeout("quiet"), True),
        (httpx.RemoteProtocolError("closed"), True),
        (_stream("data: [DONE]\n\n"), True),
        (_stream(f"data: {json.dumps(_HALF)}\n\n"), True),
    ],
    ids=[
        "refused",
        "connect timeout",
        "429",
        "500",
        "503",
        "504",
        "read timeout",
        "closed",
        "empty",
        "cut",
    ],
)
async def test_an_error_says_whether_the_server_took_the_request(
    reply: httpx.Response | Exception, taken: bool
) -> None:
    assert (await _ask(reply, one_try=True))[0].taken is taken
