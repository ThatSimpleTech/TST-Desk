"""A Claude model asked through Anthropic's own Messages API (TD-5526).

Their Chat Completions endpoint has no prompt caching, so the app asks them
through the API that does. test_prompt_caching.py has the caching; this is
the rest of what a chat needs: tools, images, thinking, errors and Stop.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.standin_server import (
    Call,
    Events,
    Reply,
    StandIn,
    messages_reply,
    text_block,
    thinking_block,
    tool_block,
)
from tests.test_cap_enforcement import make_echo_session
from tests.test_dispatch import make_classifier, start_loop, wait_for_turn
from tests.test_responses_api import (
    BOTH,
    ECHO,
    PIXEL,
    _client,
    _daemon,
    _request,
    _stream,
    _whole,
)
from tests.test_stop_check import _boundary, _deltas
from tstd.provider import (
    NO_REPLY,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    FunctionCall,
    ProviderClient,
    ProviderError,
    StreamChunk,
    ToolCall,
)
from tstd.router import TierRouter


def _model(call: Call) -> Reply | Events:
    """Thinks, says a word and calls a tool; answers once it has the result."""
    if call.path != "/v1/messages":
        return Reply({"detail": "Not Found"}, 404)
    last = call.body["messages"][-1]["content"]
    if any(block["type"] == "tool_result" for block in last):
        return messages_reply(call, text_block("The tool said hi."))
    return messages_reply(
        call,
        thinking_block(),
        text_block("Let me look."),
        tool_block("toolu_1", "echo", {"message": "hi"}),
        stop_reason="tool_use",
    )


@pytest.fixture
async def server() -> AsyncIterator[StandIn]:
    async with StandIn(_model) as standin:
        yield standin


def _asks(server: StandIn) -> ProviderClient:
    client = _client(server)
    client.api = "messages"
    return client


async def _sent(request: ChatCompletionRequest) -> dict[str, Any]:
    """The body *request* becomes on the Messages API."""
    async with StandIn(lambda call: messages_reply(call, text_block("Hi."))) as server:
        await _whole(_asks(server), request)
        return server.calls[-1].body


def _call(ident: str, arguments: str = "{}") -> ToolCall:
    return ToolCall(id=ident, function=FunctionCall(name="echo", arguments=arguments))


# ── A chat ───────────────────────────────────────────────────────────────


async def test_a_chat_with_tools_works(
    server: StandIn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _daemon(server.url, tmp_path, monkeypatch, api="messages")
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

    assert [call.path for call in server.calls] == ["/v1/messages"] * 2
    first, second = (call.body for call in server.calls)
    assert server.calls[0].headers["anthropic-version"] == "2023-06-01"
    assert first["max_tokens"] == 1_000
    assert first["output_config"] == {"effort": "medium"}
    assert isinstance(first["system"], str)
    echo = next(tool for tool in first["tools"] if tool["name"] == "echo")
    assert echo["input_schema"]["properties"] == {"message": {"type": "string"}}
    # The step's own blocks come back in their order, the thinking untouched.
    reply, result = second["messages"][-2:]
    assert reply == {
        "role": "assistant",
        "content": [
            thinking_block(),
            text_block("Let me look."),
            tool_block("toolu_1", "echo", {"message": "hi"}),
        ],
    }
    assert result["role"] == "user"
    (block,) = result["content"]
    assert (block["type"], block["tool_use_id"]) == ("tool_result", "toolu_1")
    assert "Echo: hi" in block["content"]
    await brain.close()  # type: ignore[attr-defined]


async def test_setup_tests_the_api_the_chat_will_use(
    server: StandIn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _daemon(server.url, tmp_path, monkeypatch, api="messages")
    assert (await app._test_model(None)).ok
    assert await app._provider_probe() is None
    asked = [call for call in server.calls if call.method == "POST"]
    assert {call.path for call in asked} == {"/v1/messages"}


# ── The request ──────────────────────────────────────────────────────────


async def test_a_conversation_becomes_alternating_messages() -> None:
    body = await _sent(
        _request(
            messages=[
                ChatMessage(role="system", content="Be brief."),
                ChatMessage(role="user", content="hi"),
                ChatMessage(
                    role="assistant",
                    content="Both.",
                    tool_calls=[_call("call_1", '{"message": "a"}'), _call("call_2", "")],
                ),
                ChatMessage(role="tool", content="A", tool_call_id="call_1"),
                ChatMessage(role="tool", content="", tool_call_id="call_2"),
                ChatMessage(role="user", content="go on", steer=True),
            ]
        )
    )
    assert body["system"] == "Be brief."
    assert body["messages"] == [
        {"role": "user", "content": [text_block("hi")]},
        {
            "role": "assistant",
            "content": [
                text_block("Both."),
                tool_block("call_1", "echo", {"message": "a"}),
                tool_block("call_2", "echo", {}),
            ],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "call_1", "content": "A"},
                {"type": "tool_result", "tool_use_id": "call_2"},
                text_block("go on"),
            ],
        },
    ]


async def test_a_turn_without_a_reply_is_closed_before_the_next_message() -> None:
    """TD-5530: the tool's result and the later message are not one."""
    body = await _sent(
        _request(
            messages=[
                ChatMessage(role="user", content="hi"),
                ChatMessage(role="assistant", tool_calls=[_call("call_1", "")]),
                ChatMessage(role="tool", content="A", tool_call_id="call_1"),
                ChatMessage(role="user", content="go on"),
            ]
        )
    )
    assert body["messages"][2:] == [
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": "A"}],
        },
        {"role": "assistant", "content": [text_block(NO_REPLY)]},
        {"role": "user", "content": [text_block("go on")]},
    ]


async def test_settings_go_under_their_names_there() -> None:
    extra = {"reasoning_effort": "high", "thinking": {"type": "adaptive"}, "metadata": {"a": "b"}}
    body = await _sent(_request(temperature=0.2, top_p=0.9, stop=["END"], extra_body=extra))
    assert body["max_tokens"] == 100
    assert (body["temperature"], body["top_p"]) == (0.2, 0.9)
    assert body["stop_sequences"] == ["END"]
    assert body["output_config"] == {"effort": "high"}
    assert body["thinking"] == {"type": "adaptive"}
    assert body["metadata"] == {"a": "b"}
    assert not {"reasoning_effort", "stop", "stream", "cache_control"} & set(body)


async def test_an_image_goes_as_its_bytes() -> None:
    content = [
        {"type": "text", "text": "what is this"},
        {"type": "image_url", "image_url": {"url": PIXEL}},
        {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
    ]
    body = await _sent(_request(messages=[ChatMessage(role="user", content=content)]))
    data = PIXEL.partition(",")[2]
    assert body["messages"][0]["content"] == [
        text_block("what is this"),
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}},
        {"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}},
    ]


async def test_what_the_api_would_refuse_in_a_history_is_put_right() -> None:
    """Empty text, another host's call ids, and arguments that are not JSON."""
    odd = "functions.echo:0"
    body = await _sent(
        _request(
            messages=[
                ChatMessage(role="user", content="hi"),
                ChatMessage(role="assistant", content=" \n"),
                ChatMessage(role="assistant", content="", tool_calls=[_call(odd, '{"mess')]),
                ChatMessage(role="tool", content="Bad arguments", tool_call_id=odd),
            ]
        )
    )
    _hi, reply, result = body["messages"]
    (called,) = reply["content"]
    assert called["input"] == {"INVALID_JSON": '{"mess'}
    assert called["id"] == result["content"][0]["tool_use_id"]
    assert called["id"].replace("_", "").isalnum()


@pytest.mark.parametrize(
    ("message", "gone"),
    [
        ("temperature: Extra inputs are not permitted", "temperature"),
        ("`temperature` is deprecated for this model.", "temperature"),
        ("This model does not support the effort parameter.", "output_config"),
        ("output_config.effort: Input should be 'low', 'medium' or 'high'", "output_config"),
    ],
)
@BOTH
async def test_a_setting_the_model_refuses_is_left_out(ask: Any, message: str, gone: str) -> None:
    def answer(call: Call) -> Reply | Events:
        if gone in call.body:
            error = {"type": "invalid_request_error", "message": message}
            return Reply({"type": "error", "error": error}, 400)
        return messages_reply(call, text_block("Hi."))

    async with StandIn(answer) as server:
        client = _asks(server)
        request = _request(temperature=0.0, extra_body={"reasoning_effort": "xhigh"})
        assert (await ask(client, request)).message.content == "Hi."
        assert (await ask(client, request)).message.content == "Hi."
        assert len(server.calls) == 3
        assert {"temperature", "output_config"} - set(server.calls[-1].body) == {gone}


# ── Thinking between steps ───────────────────────────────────────────────


def _after_a_step(reply: ChatCompletionResponse) -> list[ChatMessage]:
    return [
        *_request().messages,
        reply.message,
        ChatMessage(role="tool", content="Echo: hi", tool_call_id="toolu_1"),
    ]


def _kinds(call: Call) -> list[str]:
    """The kinds of block in the reply that was sent back."""
    reply = next(entry for entry in call.body["messages"] if entry["role"] == "assistant")
    return [block["type"] for block in reply["content"]]


@BOTH
async def test_thinking_goes_back_only_to_the_model_that_wrote_it(
    server: StandIn, ask: Any
) -> None:
    client = _asks(server)
    messages = _after_a_step(await ask(client, _request()))
    await ask(client, _request(messages=messages))
    assert _kinds(server.calls[-1]) == ["thinking", "text", "tool_use"]
    await ask(client, _request(model="other", messages=messages))
    assert _kinds(server.calls[-1]) == ["text", "tool_use"]


_OTHER_START = {
    "messages": [
        ChatMessage(role="system", content="Be brief."),
        ChatMessage(role="user", content="Summary of the chat so far"),
    ],
    "system": [
        ChatMessage(role="system", content="New rules"),
        ChatMessage(role="user", content="hi"),
    ],
}


@pytest.mark.parametrize("changed", [*_OTHER_START, "tools"])
@BOTH
async def test_thinking_stays_behind_once_what_led_to_it_has_changed(
    server: StandIn, ask: Any, changed: str
) -> None:
    """Current models refuse it then, with a 400 for the whole request."""
    client = _asks(server)
    messages = _after_a_step(await ask(client, _request()))
    messages = [*_OTHER_START.get(changed, messages[:2]), *messages[2:]]
    tools = None if changed == "tools" else [ECHO]
    await ask(client, _request(messages=messages, tools=tools))
    assert _kinds(server.calls[-1]) == ["text", "tool_use"]


async def test_a_model_with_a_thinking_budget_always_gets_it_back(server: StandIn) -> None:
    """Those do not compare, and refuse a running turn without its thinking."""
    client = _asks(server)
    budget = {"thinking": {"type": "enabled", "budget_tokens": 50}}
    messages = _after_a_step(await _whole(client, _request(extra_body=budget)))
    messages[1] = ChatMessage(role="user", content="Summary of the chat so far")
    await _whole(client, _request(messages=messages, extra_body=budget))
    assert _kinds(server.calls[-1]) == ["thinking", "text", "tool_use"]


async def test_blocks_between_the_calls_keep_their_places() -> None:
    first = thinking_block(signature="Zmlyc3Q=")
    second = thinking_block(signature="c2Vjb25k")
    hidden = {"type": "redacted_thinking", "data": "aGlkZGVu"}
    blocks = [
        first,
        text_block("One."),
        tool_block("toolu_1", "echo", {"message": "a"}),
        second,
        hidden,
        text_block("Two."),
        tool_block("toolu_2", "echo", {}),
    ]

    async with StandIn(
        lambda call: messages_reply(call, *blocks, stop_reason="tool_use")
    ) as server:
        client = _asks(server)
        reply = await _whole(client, _request())
        assert reply.message.content == "One.\n\nTwo."
        results = [
            ChatMessage(role="tool", content="ok", tool_call_id=ident)
            for ident in ("toolu_1", "toolu_2")
        ]
        asked = _request().messages
        await _whole(client, _request(messages=[*asked, reply.message, *results]))
        assert server.calls[-1].body["messages"][1]["content"] == blocks

        # Words the app changed since are sent as they are now, without it.
        reply.message.content = "Shortened."
        await _whole(client, _request(messages=[*asked, reply.message, *results]))
        assert _kinds(server.calls[-1]) == ["text", "tool_use", "tool_use"]


async def test_thinking_the_server_shows_is_shown() -> None:
    shown = [thinking_block("First."), thinking_block("Second."), text_block("Hi.")]
    async with StandIn(lambda call: messages_reply(call, *shown)) as server:
        chunks = await _stream(_asks(server), _request())
        thinking = [c.delta.reasoning for c in chunks if isinstance(c, StreamChunk)]
        assert "".join(t for t in thinking if t) == "First.\n\nSecond."


# ── The reply ────────────────────────────────────────────────────────────


@BOTH
async def test_the_reply_and_its_usage(server: StandIn, ask: Any) -> None:
    reply = await ask(_asks(server), _request())
    assert reply.message.content == "Let me look."
    (call,) = reply.message.tool_calls
    assert (call.id, call.function.name) == ("toolu_1", "echo")
    assert call.function.arguments == '{"message": "hi"}'
    assert reply.finish_reason == "tool_calls"
    # All of the prompt, of which 30 were read back and 5 stored.
    assert reply.usage.prompt_tokens == 50
    assert reply.usage.cached_prompt_tokens == 30
    assert reply.usage.cache_write_tokens == 5
    assert reply.usage.completion_tokens == 7


@pytest.mark.parametrize(
    ("reason", "finish"),
    [
        ("end_turn", "stop"),
        ("stop_sequence", "stop"),
        ("max_tokens", "length"),
        ("model_context_window_exceeded", "length"),
    ],
)
@BOTH
async def test_how_a_reply_ends(ask: Any, reason: str, finish: str) -> None:
    async with StandIn(
        lambda call: messages_reply(call, text_block("Hi."), stop_reason=reason)
    ) as server:
        reply = await ask(_asks(server), _request())
        assert (reply.message.content, reply.finish_reason) == ("Hi.", finish)


@BOTH
async def test_a_call_without_arguments_has_an_empty_object(ask: Any) -> None:
    async with StandIn(
        lambda call: messages_reply(call, tool_block("toolu_1", "echo", {}), stop_reason="tool_use")
    ) as server:
        reply = await ask(_asks(server), _request())
        assert reply.message.tool_calls[0].function.arguments == "{}"


# ── Errors and Stop ──────────────────────────────────────────────────────


_NO = {"type": "refusal", "category": "cyber", "explanation": "This looks like an exploit."}


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "streamed"])
async def test_a_refused_reply_is_an_error_not_an_answer(stream: bool) -> None:
    """It comes as a 200, and a call it had begun is not to be run."""

    def answer(call: Call) -> Reply | Events:
        begun = tool_block("toolu_1", "echo", {"message": "hi"})
        return messages_reply(call, begun, stop_reason="refusal", stop_details=_NO)

    async with StandIn(answer) as server:
        client = _asks(server)
        if stream:
            *_begun, error = await _stream(client, _request())
        else:
            error = await client.chat_completion(_request())
        assert isinstance(error, ProviderError)
        assert "This looks like an exploit" in error.message
        assert len(server.calls) == 1


def _broken(event: dict[str, Any], *, after_text: bool) -> Any:
    def answer(call: Call) -> Reply | Events:
        reply = messages_reply(call, text_block("Half an answer"))
        assert isinstance(reply, Events)
        return Events([*(reply.items[:4] if after_text else reply.items[:1]), event])

    return answer


def _failure(kind: str, message: str) -> dict[str, Any]:
    return {"type": "error", "error": {"type": kind, "message": message}}


@pytest.mark.parametrize(
    ("status", "error", "code", "retryable"),
    [
        (429, _failure("rate_limit_error", "Slow down."), "rate_limited", True),
        (529, _failure("overloaded_error", "Overloaded"), "overloaded", True),
        (
            400,
            _failure("invalid_request_error", "prompt is too long: 210000 tokens > 200000 maximum"),
            "context_overflow",
            False,
        ),
        (
            400,
            _failure(
                "invalid_request_error",
                "input length and `max_tokens` exceed context limit: 199000 + 8000 > 200000",
            ),
            "context_overflow",
            False,
        ),
    ],
)
async def test_an_error_is_the_same_as_a_status_or_an_event(
    status: int, error: dict[str, Any], code: str, retryable: bool
) -> None:
    async with StandIn(lambda _call: Reply(error, status)) as server:
        answer = await _asks(server).chat_completion(_request())
        assert isinstance(answer, ProviderError)
        assert (answer.code, answer.retryable) == (code, retryable)
    async with StandIn(_broken(error, after_text=False)) as server:
        (answer,) = await _stream(_asks(server), _request())
        assert isinstance(answer, ProviderError)
        assert (answer.code, answer.retryable) == (code, retryable)


async def test_an_error_event_partway_discards_the_reply() -> None:
    error = _failure("overloaded_error", "Overloaded")
    async with StandIn(_broken(error, after_text=True)) as server:
        *_text, answer = await _stream(_asks(server), _request())
        assert isinstance(answer, ProviderError)
        assert answer.code == "stream_interrupted"
        assert "Overloaded" in answer.message


async def test_a_stream_that_ends_early_is_not_an_answer() -> None:
    def answer(call: Call) -> Reply | Events:
        reply = messages_reply(call, text_block("Half an answer"))
        assert isinstance(reply, Events)
        return Events(reply.items[:4])

    async with StandIn(answer) as server:
        *_text, error = await _stream(_asks(server), _request())
        assert isinstance(error, ProviderError)
        assert error.code == "stream_interrupted"


async def test_stopping_hangs_up() -> None:
    def answer(call: Call) -> Reply | Events:
        reply = messages_reply(call, text_block("On and on"))
        assert isinstance(reply, Events)
        return Events(reply.items[:4], hold=True)

    async with StandIn(answer) as server:
        stream = _asks(server).chat_completion_stream(_request())
        async for item in stream:
            assert isinstance(item, StreamChunk)
            break
        await stream.aclose()  # type: ignore[attr-defined]
        await asyncio.wait_for(server.hung_up.wait(), 3)
