"""ERR2A-09: a rejected key in one chat never closes a client another chat is using."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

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
from tstd.provider_refresh import RefreshingProvider

OLD, NEW = "sk-old-0000000000000000", "sk-new-1111111111111111"


def _request() -> ChatCompletionRequest:
    return ChatCompletionRequest(model="m", messages=[ChatMessage(role="user", content="hi")])


def _ok() -> ChatCompletionResponse:
    return ChatCompletionResponse(
        id="1", model="m", message=ChatMessage(role="assistant", content="ok"), finish_reason="stop"
    )


class _Client:
    """Answers 401 to `reject`, otherwise waits on `gate` and answers ok."""

    def __init__(self, api_key: str, gate: asyncio.Event | None = None) -> None:
        self.api_key = api_key
        self.gate = gate
        self.closed = False
        self.reject = False

    async def close(self) -> None:
        self.closed = True

    async def chat_completion(
        self, request: ChatCompletionRequest
    ) -> ChatCompletionResponse | ProviderError:
        del request
        if self.reject:
            return ProviderError(code="auth_failed", message="no", status_code=401)
        if self.gate is not None:
            await self.gate.wait()
        if self.closed:
            raise RuntimeError("Cannot send a request, as the client has been closed.")
        return _ok()

    def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        raise NotImplementedError


@pytest.mark.asyncio
async def test_a_chat_in_flight_keeps_its_client_through_another_chats_rotation() -> None:
    gate = asyncio.Event()
    old = _Client(OLD, gate)
    new = _Client(NEW)

    async def rebuild() -> _Client:
        return new

    handle = RefreshingProvider(
        old,
        credential_id="k",
        credential_name="Gateway",
        base_url="http://127.0.0.1:9/v1",
        rebuild=rebuild,
    )
    chat_a = asyncio.create_task(handle.chat_completion(_request()))
    await asyncio.sleep(0)
    # Chat B is rejected while A waits; the key was rotated in the keychain.
    old.reject = True
    b = await handle.chat_completion(_request())
    assert isinstance(b, ChatCompletionResponse), b
    assert old.closed is False, "A still holds the old client"
    old.reject = False
    gate.set()
    a = await chat_a
    assert isinstance(a, ChatCompletionResponse), a
    assert old.closed is True, "retired client closes when its last call ends"
    assert new.closed is False
    await handle.close()


@pytest.mark.asyncio
async def test_a_call_on_a_closed_client_fails_the_call_not_the_session() -> None:
    client = ProviderClient(
        "http://127.0.0.1:9/v1",
        None,
        retry_config=RetryConfig(max_retries=1, initial_delay=0.001, max_delay=0.001),
    )
    await client.close()
    result = await client.chat_completion(_request())
    assert isinstance(result, ProviderError)
    assert result.code == "connection_error"
