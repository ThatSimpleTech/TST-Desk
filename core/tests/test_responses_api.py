"""A model that takes tools only on the Responses API works in a chat (TD-5517).

OpenAI's current models refuse function tools on Chat Completions, some of
them outright and some once reasoning is on, and the refusal points at
``/v1/responses``. Every chat of this app sends tools, so none of them got
past the first message. The stand-in here refuses the same way.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.standin_server import (
    Call,
    Events,
    Reply,
    StandIn,
    call_item,
    chat_reply,
    reasoning_item,
    responses_reply,
    text_item,
)
from tests.test_cap_enforcement import make_echo_session
from tests.test_dispatch import make_classifier, start_loop, wait_for_turn
from tests.test_stop_check import _boundary, _deltas
from tstd.config import ModelConfig, Preset, ProviderRetryConfig, TierConfig
from tstd.daemon import Daemon
from tstd.protocol import CostUpdate
from tstd.provider import (
    NO_REPLY,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    FunctionCall,
    FunctionDefinition,
    ProviderClient,
    ProviderError,
    RetryConfig,
    StreamChunk,
    ToolCall,
    ToolDefinition,
    complete_streamed,
)
from tstd.router import TierRouter

PIXEL = "data:image/png;base64," + base64.b64encode(b"png").decode()
ECHO = ToolDefinition(
    function=FunctionDefinition(
        name="echo",
        description="Echo it back",
        parameters={"type": "object", "properties": {"message": {"type": "string"}}},
    )
)
_POINTER = (
    "Function tools with reasoning_effort are not supported for {model} in "
    "/v1/chat/completions. Please use /v1/responses instead."
)


def _error(message: str, status: int = 400, **over: Any) -> Reply:
    error = {"message": message, "type": "invalid_request_error", "param": None, "code": None}
    return Reply({"error": {**error, **over}}, status)


def _pointed(call: Call) -> Reply | None:
    """The refusal of tools on Chat Completions."""
    if call.path == "/v1/chat/completions" and "tools" in call.body:
        return _error(_POINTER.format(model=call.body["model"]))
    return None


def _tools_on_responses(call: Call) -> Reply | Events:
    """Chat Completions without tools; with them, only the Responses API."""
    if call.method == "GET":  # the setup test also asks whether this is Ollama
        return Reply({"detail": "Not Found"}, 404)
    refused = _pointed(call)
    if refused is not None:
        return refused
    if call.path == "/v1/chat/completions":
        return chat_reply(call, "Plain answer.")
    if any(item.get("type") == "function_call_output" for item in call.body["input"]):
        return responses_reply(call, text_item("The tool said hi.", phase="final_answer"))
    return responses_reply(
        call,
        reasoning_item(),
        text_item("Let me look.", phase="commentary"),
        call_item("call_1", "echo", '{"message": "hi"}'),
    )


def _tier(url: str, slug: str = "brain", **over: Any) -> TierConfig:
    fields: dict[str, Any] = {
        "slug": slug,
        "base_url": url,
        "input_price": 1.0,
        "output_price": 2.0,
        "cache_read_price": 0.5,
        "context_window": 100_000,
        "max_output_tokens": 1_000,
        "reasoning_effort": True,
    }
    return TierConfig(**{**fields, **over})


def _daemon(url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **over: Any) -> Daemon:
    config = ModelConfig(
        presets={
            "test": Preset(
                brain=_tier(url, "brain", **over),
                worker=_tier(url, "worker", **over),
                validator=_tier(url, "validator", **over),
            )
        },
        active_preset="test",
        provider_retry=ProviderRetryConfig(max_retries=0),
    )
    monkeypatch.setattr("tstd.daemon.cached_config", lambda: config)
    return Daemon(data_dir=tmp_path / "data")


@pytest.fixture
async def server() -> AsyncIterator[StandIn]:
    async with StandIn(_tools_on_responses) as standin:
        yield standin


def _client(server: StandIn) -> ProviderClient:
    return ProviderClient(server.url, None, retry_config=RetryConfig(max_retries=0))


def _request(**over: Any) -> ChatCompletionRequest:
    fields: dict[str, Any] = {
        "model": "m",
        "messages": [
            ChatMessage(role="system", content="Be brief."),
            ChatMessage(role="user", content="hi"),
        ],
        "tools": [ECHO],
        "max_tokens": 100,
    }
    return ChatCompletionRequest(**{**fields, **over})


async def _stream(
    client: ProviderClient, request: ChatCompletionRequest
) -> list[StreamChunk | ProviderError]:
    return [item async for item in client.chat_completion_stream(request)]


async def _whole(client: ProviderClient, request: ChatCompletionRequest) -> ChatCompletionResponse:
    answer = await client.chat_completion(request)
    assert isinstance(answer, ChatCompletionResponse), answer
    return answer


async def _folded(client: ProviderClient, request: ChatCompletionRequest) -> ChatCompletionResponse:
    answer = await complete_streamed(client, request)
    assert isinstance(answer, ChatCompletionResponse), answer
    return answer


BOTH = pytest.mark.parametrize("ask", [_whole, _folded], ids=["whole", "streamed"])


# ── The row's own test ───────────────────────────────────────────────────


async def test_a_chat_with_tools_works(
    server: StandIn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _daemon(server.url, tmp_path, monkeypatch)
    session, dispatcher = make_echo_session(tmp_path, _boundary())
    dispatcher.classifier = make_classifier(str(tmp_path))
    brain = await app._client_for(app.config.tier("brain"))
    await start_loop(
        session, TierRouter(lead_turns=80), brain, app.config, dispatcher.registry, dispatcher
    )
    await session.add_user_message("say hi with the tool")
    done = await wait_for_turn(session, 1)
    assert not done.failed, done.error_code
    assert "The tool said hi." in _deltas(session)

    paths = [call.path for call in server.calls]
    assert paths == ["/v1/chat/completions", "/v1/responses", "/v1/responses"]
    first, second = server.calls[1].body, server.calls[2].body
    assert first["store"] is False
    assert first["reasoning"] == {"effort": "medium"}
    echo = next(tool for tool in first["tools"] if tool["name"] == "echo")
    assert echo["type"] == "function"
    assert echo["strict"] is False
    # The step's own items come back in their order, the reasoning untouched.
    tail = second["input"][-4:]
    assert tail[0] == reasoning_item()
    assert (tail[1]["role"], tail[1]["phase"]) == ("assistant", "commentary")
    assert tail[2] == {
        "type": "function_call",
        "call_id": "call_1",
        "name": "echo",
        "arguments": '{"message": "hi"}',
    }
    assert tail[3]["type"] == "function_call_output"
    assert tail[3]["call_id"] == "call_1"
    assert "Echo: hi" in tail[3]["output"]
    # Cached tokens are priced as cached: 20 plain and 30 cached in, 7 out.
    costs = [e for e in session.event_log.all_events if isinstance(e, CostUpdate)]
    assert costs[-1].session_cost == pytest.approx(2 * (20 * 1.0 + 30 * 0.5 + 7 * 2.0) / 1e6)
    await brain.close()  # type: ignore[attr-defined]


# ── Chosen by what the server says ───────────────────────────────────────


@BOTH
async def test_the_choice_is_kept_per_server_and_model(server: StandIn, ask: Any) -> None:
    client = _client(server)
    await ask(client, _request())
    await ask(client, _request())
    # A call without tools goes the same way: one model, one API.
    await ask(client, _request(tools=None))
    await ask(client, _request(model="other", tools=None))
    assert [call.path for call in server.calls] == [
        "/v1/chat/completions",
        "/v1/responses",
        "/v1/responses",
        "/v1/responses",
        "/v1/chat/completions",
    ]


async def test_a_model_served_only_there_is_a_404_that_says_so() -> None:
    def answer(call: Call) -> Reply | Events:
        if call.path == "/v1/chat/completions":
            return _error(
                "This model is only supported in v1/responses and not in v1/chat/completions.",
                404,
                param="model",
            )
        return responses_reply(call, text_item("Hi."))

    async with StandIn(answer) as server:
        assert (await _whole(_client(server), _request(tools=None))).message.content == "Hi."


async def test_a_refusal_that_points_nowhere_is_not_sent_elsewhere() -> None:
    async with StandIn(lambda _call: _error("Tools are not supported.")) as server:
        answer = await _client(server).chat_completion(_request())
        assert isinstance(answer, ProviderError)
        assert [call.path for call in server.calls] == ["/v1/chat/completions"]


_QUOTED = "<function=echo>{'message': 'move the client to /v1/responses'}"
_TOOL_USE_FAILED = {
    "message": "Failed to call a function. See 'failed_generation' for more details.",
    "code": "tool_use_failed",
    "failed_generation": _QUOTED,
}


@pytest.mark.parametrize(
    "body",
    [
        {"error": _TOOL_USE_FAILED},
        {"error": {"message": "GroqException - " + json.dumps({"error": _TOOL_USE_FAILED})}},
        {"detail": [{"loc": ["body", "messages", 0], "msg": "Bad role", "input": _QUOTED}]},
        {"error": {"message": f"Error code: 400 - { ({'error': _TOOL_USE_FAILED}) }"}},
        {"message": f"1 validation error: { ({'loc': ('body', 0), 'input': [_QUOTED]}) }"},
        {"error": {"message": "In {{x}}: " + json.dumps({"error": _TOOL_USE_FAILED})}},
        {
            "error": {
                "message": "1 validation error for Request\nmessages.0\n  Input should be a valid "
                "string [type=string_type, input_value='move it to /v1/responses', input_type=str]"
            }
        },
        {"error": {"message": "Invalid value: 'It's done: use /v1/responses instead'."}},
        {"error": {"message": 'The content "please use /v1/responses instead" was blocked.'}},
    ],
    ids=[
        "the server",
        "a gateway in front of it",
        "a check of the request",
        "a gateway, the way Python prints it",
        "a check, the way Python prints it",
        "after a brace of another kind",
        "a check, in its own sentence",
        "a value in quotes",
        "a content in quotes",
    ],
)
@BOTH
async def test_a_refusal_that_quotes_the_chat_is_not_sent_elsewhere(
    ask: Any, body: dict[str, Any]
) -> None:
    """What the chat or the model wrote about that API is no advice from the server."""
    left = [Reply(body, 400)]

    def answer(call: Call) -> Reply | Events:
        if call.path != "/v1/chat/completions":
            return responses_reply(call, text_item("From elsewhere."))
        return left.pop() if left else chat_reply(call, "Hi.")

    async with StandIn(answer) as server:
        client = _client(server)
        with pytest.raises(AssertionError, match="bad_request"):
            await ask(client, _request())
        assert (await ask(client, _request())).message.content == "Hi."
        assert {call.path for call in server.calls} == {"/v1/chat/completions"}


@pytest.mark.parametrize(
    "body",
    [
        {"detail": _POINTER.format(model="m")},
        {"error": _POINTER.format(model="m")},
        {
            "error": {
                "message": "BadRequestError: OpenAIException - "
                + json.dumps({"error": {"message": _POINTER.format(model="m")}})
                + " Received Model Group=m"
            }
        },
        {"error": {"message": f"400 - { ({'error': {'message': _POINTER.format(model='m')}}) }"}},
        {"error": {"message": "{code: 400} " + _POINTER.format(model="m")}},
        {"error": {"message": f"upstream said '{_POINTER.format(model='m')}'"}},
        {"error": {"message": "Unsupported parameter: 'tools'. Use '/v1/responses' instead."}},
        {"error": {"message": "Invalid value: 'tools'. It's only supported in v1/responses."}},
        {"error": {"message": "This model is only available through the Responses API."}},
    ],
    ids=[
        "detail",
        "error",
        "a gateway in front of it",
        "a gateway, the way Python prints it",
        "after a brace of another kind",
        "a whole sentence in quotes",
        "the path in quotes",
        "after a value in quotes",
        "by its name",
    ],
)
async def test_the_advice_is_found_where_servers_put_it(body: dict[str, Any]) -> None:
    def answer(call: Call) -> Reply | Events:
        if call.path == "/v1/chat/completions":
            return Reply(body, 400)
        return responses_reply(call, text_item("Hi."))

    async with StandIn(answer) as server:
        assert (await _whole(_client(server), _request())).message.content == "Hi."


async def test_a_reply_that_breaks_off_is_not_asked_for_again_elsewhere() -> None:
    """Part of it was shown already: a second answer would run on from there."""

    def answer(call: Call) -> Reply | Events:
        if call.path != "/v1/chat/completions":
            return responses_reply(call, text_item("A second answer."))
        return Events(
            (
                {"id": "c", "choices": [{"index": 0, "delta": {"content": "Half an ans"}}]},
                {"error": {"message": "Upstream: please use /v1/responses", "code": 400}},
            )
        )

    async with StandIn(answer) as server:
        *text, error = await _stream(_client(server), _request())
        assert [c.delta.content for c in text if isinstance(c, StreamChunk)] == ["Half an ans"]
        assert isinstance(error, ProviderError) and error.code == "stream_interrupted"
        assert [call.path for call in server.calls] == ["/v1/chat/completions"]


async def test_a_server_without_that_api_gets_the_request_without_effort() -> None:
    """A gateway passes the model's refusal on but has no ``/responses``."""

    def answer(call: Call) -> Reply | Events:
        if call.path != "/v1/chat/completions":
            return Reply({"detail": "Not Found"}, 404)
        if "reasoning_effort" in call.body:
            return _error(_POINTER.format(model="m"))
        return chat_reply(call, "Hi.")

    async with StandIn(answer) as server:
        client = _client(server)
        request = _request(extra_body={"reasoning_effort": "high"})
        assert (await _whole(client, request)).message.content == "Hi."
        assert (await _folded(client, request)).message.content == "Hi."
        assert [call.path.rpartition("/v1/")[2] for call in server.calls] == [
            "chat/completions",
            "responses",
            "chat/completions",
            "chat/completions",
        ]


async def test_a_server_that_has_neither_shows_the_refusal_that_points_there() -> None:
    def answer(call: Call) -> Reply | Events:
        return _pointed(call) or Reply({"detail": "Not Found"}, 404)

    async with StandIn(answer) as server:
        error = await _client(server).chat_completion(_request())
        assert isinstance(error, ProviderError)
        assert "Please use /v1/responses" in error.message


async def test_the_model_entry_can_set_it(
    server: StandIn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _daemon(server.url, tmp_path, monkeypatch, api="responses")
    assert (await app._test_model(None)).ok
    assert await app._provider_probe() is None
    asked = [call for call in server.calls if call.method == "POST"]
    assert {call.path for call in asked} == {"/v1/responses"}
    # Fewer output tokens than the API takes would be refused.
    assert asked[-1].body["max_output_tokens"] == 16


async def test_an_entry_set_to_chat_stays_there(
    server: StandIn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _daemon(server.url, tmp_path, monkeypatch, api="chat")
    client = await app._client_for(app.config.tier("brain"))
    answer = await client.chat_completion(_request(model="brain"))  # type: ignore[attr-defined]
    assert isinstance(answer, ProviderError)
    assert {call.path for call in server.calls} == {"/v1/chat/completions"}


async def test_two_entries_on_one_server_keep_their_own_choice(
    server: StandIn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _daemon(server.url, tmp_path, monkeypatch)
    chat = await app._client_for(_tier(server.url, api="chat"))
    responses = await app._client_for(_tier(server.url, api="responses"))
    assert chat is not responses


# ── The request ──────────────────────────────────────────────────────────


async def _sent(request: ChatCompletionRequest, answer: Any = None) -> dict[str, Any]:
    """The body *request* becomes on the Responses API."""
    async with StandIn(answer or _tools_on_responses) as server:
        client = _client(server)
        client.api = "responses"
        await _whole(client, request)
        return server.calls[-1].body


async def test_what_the_messages_become() -> None:
    call = ToolCall(id="call_9", function=FunctionCall(name="echo", arguments='{"message":"x"}'))
    picture = {"type": "image_url", "image_url": {"url": PIXEL}}
    body = await _sent(
        _request(
            messages=[
                ChatMessage(role="system", content="Be brief."),
                ChatMessage(role="user", content=[{"type": "text", "text": "See"}, picture]),
                ChatMessage(role="assistant", content="Looking.", tool_calls=[call]),
                ChatMessage(role="tool", content="done", tool_call_id="call_9"),
                ChatMessage(role="user", content="and now?"),
            ],
            temperature=0.0,
        )
    )
    assert body["instructions"] == "Be brief."
    assert body["input"] == [
        {
            "type": "message",
            "role": "user",
            "content": [
                {"type": "input_text", "text": "See"},
                {"type": "input_image", "image_url": PIXEL},
            ],
        },
        {"type": "message", "role": "assistant", "content": "Looking."},
        {
            "type": "function_call",
            "call_id": "call_9",
            "name": "echo",
            "arguments": '{"message":"x"}',
        },
        {"type": "function_call_output", "call_id": "call_9", "output": "done"},
        # The turn before got no reply (TD-5530).
        {"type": "message", "role": "assistant", "content": NO_REPLY},
        {"type": "message", "role": "user", "content": "and now?"},
    ]
    assert body["max_output_tokens"] == 100
    assert body["temperature"] == 0.0
    assert "messages" not in body
    assert "max_tokens" not in body


async def test_extra_fields_ride_along() -> None:
    body = await _sent(
        _request(
            extra_body={
                "reasoning_effort": "high",
                "reasoning": {"summary": "auto"},
                "service_tier": "flex",
            }
        )
    )
    assert body["reasoning"] == {"effort": "high", "summary": "auto"}
    assert body["service_tier"] == "flex"
    assert "reasoning_effort" not in body


async def test_a_call_id_of_another_provider_is_made_to_fit() -> None:
    """A chat that began on another model keeps working after a switch."""
    odd = "functions.echo:0" + "x" * 80
    call = ToolCall(id=odd, function=FunctionCall(name="echo", arguments="{}"))
    body = await _sent(
        _request(
            messages=[
                ChatMessage(role="user", content="hi"),
                ChatMessage(role="assistant", tool_calls=[call]),
                ChatMessage(role="tool", content="done", tool_call_id=odd),
            ]
        )
    )
    _user, asked, answered = body["input"]
    assert asked["call_id"] == answered["call_id"]
    assert len(asked["call_id"]) <= 64


async def test_a_setting_refused_there_is_left_out_there(server: StandIn) -> None:
    def answer(call: Call) -> Reply | Events:
        if call.path == "/v1/responses" and "temperature" in call.body:
            return _error(
                "Unsupported parameter: 'temperature' is not supported with this model.",
                param="temperature",
            )
        return _tools_on_responses(call)

    async with StandIn(answer) as standin:
        client = _client(standin)
        await _whole(client, _request(temperature=0.0))
        await _folded(client, _request(temperature=0.0))
        assert client.refused.left_out(standin.url, "m") == ["temperature"]
        assert "temperature" not in standin.calls[-1].body
        assert len(standin.calls) == 4


# ── Reasoning between steps ──────────────────────────────────────────────


def _after_a_step(reply: ChatCompletionResponse) -> list[ChatMessage]:
    return [
        ChatMessage(role="user", content="hi"),
        reply.message,
        ChatMessage(role="tool", content="Echo: hi", tool_call_id="call_1"),
    ]


@BOTH
async def test_reasoning_goes_back_only_to_the_model_that_wrote_it(
    server: StandIn, ask: Any
) -> None:
    client = _client(server)
    messages = _after_a_step(await ask(client, _request()))
    await ask(client, _request(messages=messages))
    kinds = [item["type"] for item in server.calls[-1].body["input"]]
    assert kinds == ["message", "reasoning", "message", "function_call", "function_call_output"]

    await ask(client, _request(model="other", messages=messages))
    kinds = [item["type"] for item in server.calls[-1].body["input"]]
    assert kinds == ["message", "message", "function_call", "function_call_output"]
    # Nor does Chat Completions ever see it.
    await ask(client, _request(model="plain", messages=messages, tools=None))
    assert "reasoning_details" not in str(server.calls[-1].body)


async def test_reasoning_whose_call_is_gone_is_not_sent_alone(server: StandIn) -> None:
    """The API refuses a reasoning item without the item that followed it."""
    client = _client(server)
    reply = await _whole(client, _request())
    reply.message.tool_calls = None
    reply.message.content = None
    again = ChatMessage(role="user", content="go on")
    await _whole(client, _request(messages=[*_after_a_step(reply)[:2], again]))
    assert [item["type"] for item in server.calls[-1].body["input"]] == ["message", "message"]


async def test_thinking_the_server_shows_is_shown() -> None:
    def answer(call: Call) -> Reply | Events:
        at = {"output_index": 0, "item_id": "rs_1"}
        kind = "response.reasoning_summary_text.delta"
        reply = responses_reply(call, reasoning_item(), text_item("Hi."))
        assert isinstance(reply, Events)
        first, *rest = reply.items
        return Events(
            [
                first,
                {"type": kind, **at, "summary_index": 0, "delta": "First."},
                {"type": kind, **at, "summary_index": 1, "delta": "Second."},
                *rest,
            ]
        )

    async with StandIn(answer) as server:
        client = _client(server)
        client.api = "responses"
        chunks = await _stream(client, _request())
        thinking = [c.delta.reasoning for c in chunks if isinstance(c, StreamChunk)]
        assert "".join(t for t in thinking if t) == "First.\n\nSecond."


# ── The reply ────────────────────────────────────────────────────────────


@BOTH
async def test_the_reply_and_its_usage(server: StandIn, ask: Any) -> None:
    reply = await ask(_client(server), _request())
    assert reply.message.content == "Let me look."
    (call,) = reply.message.tool_calls
    assert (call.id, call.function.name) == ("call_1", "echo")
    assert call.function.arguments == '{"message": "hi"}'
    assert reply.finish_reason == "tool_calls"
    assert reply.usage.prompt_tokens == 50
    assert reply.usage.cached_prompt_tokens == 30
    assert reply.usage.cache_write_tokens == 5
    assert reply.usage.completion_tokens == 7


@pytest.mark.parametrize(
    ("over", "finish"),
    [
        ({}, "stop"),
        (
            {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}},
            "length",
        ),
        (
            {"status": "incomplete", "incomplete_details": {"reason": "content_filter"}},
            "content_filter",
        ),
    ],
)
@BOTH
async def test_how_a_reply_ends(ask: Any, over: dict[str, Any], finish: str) -> None:
    async with StandIn(lambda call: responses_reply(call, text_item("Hi."), **over)) as server:
        client = _client(server)
        client.api = "responses"
        reply = await ask(client, _request())
        assert (reply.message.content, reply.finish_reason) == ("Hi.", finish)


@BOTH
async def test_two_messages_and_a_refusal_are_all_shown(ask: Any) -> None:
    said_no = {**text_item(""), "content": [{"type": "refusal", "refusal": "I can't do that."}]}

    async with StandIn(
        lambda call: responses_reply(call, text_item("One.", phase="commentary"), said_no)
    ) as server:
        client = _client(server)
        client.api = "responses"
        reply = await ask(client, _request())
        assert reply.message.content == "One.\n\nI can't do that."
        # And they go back as the two messages they were.
        again = [ChatMessage(role="user", content="hi"), reply.message]
        await ask(client, _request(messages=[*again, ChatMessage(role="user", content="ok")]))
        sent = [item["content"] for item in server.calls[-1].body["input"]]
        assert sent == ["hi", "One.", "I can't do that.", "ok"]


# ── Errors and Stop ──────────────────────────────────────────────────────


def _broken(event: dict[str, Any], *, after_text: bool) -> Any:
    def answer(call: Call) -> Reply | Events:
        reply = responses_reply(call, text_item("Half an ans"))
        assert isinstance(reply, Events)
        return Events([*(reply.items[:3] if after_text else reply.items[:1]), event])

    return answer


_FAILED = {
    "type": "response.failed",
    "response": {
        "id": "resp_1",
        "status": "failed",
        "error": {"code": "server_error", "message": "The model had an error."},
    },
}


@pytest.mark.parametrize(
    ("event", "code", "retryable"),
    [
        (
            {
                "type": "error",
                "code": "rate_limit_exceeded",
                "message": "Slow down.",
                "param": None,
            },
            "rate_limited",
            True,
        ),
        (_FAILED, "server_error", True),
        (
            {
                "type": "error",
                "code": "context_length_exceeded",
                "message": "Your input exceeds the context window of this model.",
                "param": "input",
            },
            "context_overflow",
            False,
        ),
    ],
)
async def test_an_error_event_before_any_text(
    event: dict[str, Any], code: str, retryable: bool
) -> None:
    async with StandIn(_broken(event, after_text=False)) as server:
        client = _client(server)
        client.api = "responses"
        (error,) = await _stream(client, _request())
        assert isinstance(error, ProviderError)
        assert (error.code, error.retryable) == (code, retryable)


async def test_an_error_event_partway_discards_the_reply() -> None:
    async with StandIn(_broken(_FAILED, after_text=True)) as server:
        client = _client(server)
        client.api = "responses"
        *_text, error = await _stream(client, _request())
        assert isinstance(error, ProviderError)
        assert error.code == "stream_interrupted"
        assert error.endpoint_failed
        assert "The model had an error" in error.message


async def test_a_failed_whole_reply_is_an_error() -> None:
    async with StandIn(lambda _call: Reply(_FAILED["response"])) as server:
        client = _client(server)
        client.api = "responses"
        error = await client.chat_completion(_request())
        assert isinstance(error, ProviderError)
        assert error.message == "The model had an error."


async def test_a_stream_that_ends_early_is_not_an_answer() -> None:
    def answer(call: Call) -> Reply | Events:
        reply = responses_reply(call, text_item("Half an ans"))
        assert isinstance(reply, Events)
        return Events(reply.items[:3])

    async with StandIn(answer) as server:
        client = _client(server)
        client.api = "responses"
        *_text, error = await _stream(client, _request())
        assert isinstance(error, ProviderError)
        assert error.code == "stream_interrupted"


async def test_stopping_hangs_up() -> None:
    def answer(call: Call) -> Reply | Events:
        reply = responses_reply(call, text_item("On and on"))
        assert isinstance(reply, Events)
        return Events(reply.items[:3], hold=True)

    async with StandIn(answer) as server:
        client = _client(server)
        client.api = "responses"
        stream = client.chat_completion_stream(_request())
        async for item in stream:
            assert isinstance(item, StreamChunk)
            break
        await stream.aclose()  # type: ignore[attr-defined]
        await asyncio.wait_for(server.hung_up.wait(), 3)
