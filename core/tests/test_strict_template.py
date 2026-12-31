"""A strict chat template takes what joins a running turn (TD-5548).

Mistral's templates want user and assistant in turn and count neither tool
calls nor their results. What the app adds as a user message after a tool
step was refused by them: a message sent meanwhile, a to-do list that is still
open, the images a tool returned. One that stays in the chat made every later
turn fail as well.
"""

from __future__ import annotations

import base64
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from tests.standin_server import Call, Events, Reply, StandIn, chat_reply
from tests.test_loop import wait_for_turn
from tests.test_responses_api import _client, _folded, _whole
from tests.test_turn_failure_card import _Alternating, _answer, _loop, _of
from tstd.protocol import TurnComplete
from tstd.provider import (
    ChatCompletionRequest,
    ChatMessage,
    FunctionCall,
    ProviderError,
    ToolCall,
)
from tstd.request_adapt import STILL_AT_WORK

BOTH = pytest.mark.parametrize("ask", [_whole, _folded], ids=["whole", "streamed"])
PIXEL = "data:image/png;base64," + base64.b64encode(b"png").decode()
_MUST = "After the optional system message, conversation roles must alternate user/assistant/..."
LINE = {"role": "assistant", "content": STILL_AT_WORK}


def _step(ident: str, content: Any = "the file") -> list[ChatMessage]:
    call = ToolCall(id=ident, function=FunctionCall(name="fs_read", arguments="{}"))
    return [
        ChatMessage(role="assistant", tool_calls=[call]),
        ChatMessage(role="tool", content=content, tool_call_id=ident),
    ]


START = [
    ChatMessage(role="system", content="You help."),
    ChatMessage(role="user", content="read it"),
]
STEER = ChatMessage(role="user", content="and the other one", steer=True)
TODO = ChatMessage(role="user", content="Still open: 2. test it", steer=True, check=True)
IMAGE = [
    {"type": "text", "text": "a screenshot"},
    {"type": "image_url", "image_url": {"url": PIXEL}},
]
JOINS = {
    "sent meanwhile": [*START, *_step("c1"), STEER],
    "open to-do list": [*START, *_step("c1"), TODO],
    "images of a tool": [*START, *_step("c1", IMAGE)],
    "all of them": [*START, *_step("c1", IMAGE), STEER, *_step("c2"), TODO, *_step("c3", IMAGE)],
    "a later turn": [
        *START,
        *_step("c1"),
        STEER,
        ChatMessage(role="assistant", content="Read both."),
        ChatMessage(role="user", content="thanks"),
    ],
}


def _request(messages: list[ChatMessage], model: str = "strict") -> ChatCompletionRequest:
    return ChatCompletionRequest(model=model, messages=messages, max_tokens=100)


def _in_turn(messages: list[dict[str, Any]]) -> bool:
    """As the templates count: from a user message on, one and then the other."""
    said = [
        m["role"]
        for m in messages
        if m["role"] == "user" or (m["role"] == "assistant" and not m.get("tool_calls"))
    ]
    return said[:1] == ["user"] and all(one != two for one, two in pairwise(said))


def _hosted(messages: list[dict[str, Any]]) -> bool:
    """As Mistral's own API: no user message right after a tool's result."""
    return all((a["role"], b["role"]) != ("tool", "user") for a, b in pairwise(messages))


def _strict(refusal: Reply, takes: Any = _in_turn) -> Any:
    def answer(call: Call) -> Reply | Events:
        if call.body["model"] == "strict" and not takes(call.body["messages"]):
            return refusal
        return chat_reply(call, "Hi.")

    return answer


def _said(text: str, status: int) -> Reply:
    return Reply({"error": {"message": text, "type": "BadRequestError"}}, status)


@pytest.mark.parametrize("messages", JOINS.values(), ids=JOINS)
@BOTH
async def test_what_joins_a_running_turn_is_taken(ask: Any, messages: list[ChatMessage]) -> None:
    async with StandIn(_strict(_said(_MUST, 400))) as server:
        client = _client(server)
        assert (await ask(client, _request(messages))).message.content == "Hi."
        assert (await ask(client, _request(messages))).message.content == "Hi."
        # One refusal teaches it: the second time the first request is right.
        assert [_in_turn(call.body["messages"]) for call in server.calls] == [False, True, True]
        # Nothing is lost or moved: only the line is new, each time after a result.
        plain, *mended = [call.body["messages"] for call in server.calls]
        for sent in mended:
            assert [m for m in sent if m != LINE] == plain
            assert all(
                sent[i - 1]["role"] == "tool" and sent[i + 1]["role"] == "user"
                for i, m in enumerate(sent)
                if m == LINE
            )


@pytest.mark.parametrize(
    ("refusal", "takes"),
    [
        (_said(f"Error: Jinja Exception: {_MUST}", 500), _in_turn),
        (_said(f"jinja2.exceptions.TemplateError: {_MUST}", 400), _in_turn),
        (_said(f"litellm.BadRequestError: Hosted_vllmException - {_MUST}", 400), _in_turn),
        (_said("Unexpected role 'user' after role 'tool'", 400), _hosted),
        (
            Reply(
                {
                    "object": "error",
                    "message": "Unexpected role 'user' after role 'tool'",
                    "type": "invalid_request_message_order",
                    "code": "3230",
                },
                400,
            ),
            _hosted,
        ),
    ],
    ids=["llama.cpp", "a Python server", "a gateway", "the hosted API", "the same, unwrapped"],
)
async def test_the_words_servers_refuse_it_with(refusal: Reply, takes: Any) -> None:
    async with StandIn(_strict(refusal, takes)) as server:
        answer = await _whole(_client(server), _request(JOINS["all of them"]))
        assert answer.message.content == "Hi."
        assert len(server.calls) == 2


async def test_another_model_gets_the_request_it_always_got() -> None:
    async with StandIn(_strict(_said(_MUST, 400))) as server:
        client = _client(server)
        await _whole(client, _request(JOINS["all of them"]))
        for messages in JOINS.values():
            request = _request(messages, model="any other")
            await _whole(client, request)
            sent = server.calls[-1].body["messages"]
            assert sent == request.to_dict()["messages"]
            assert LINE not in sent


async def test_a_refusal_the_line_does_not_cure_is_handed_on() -> None:
    async with StandIn(lambda _call: _said(_MUST, 400)) as server:
        client = _client(server)
        nothing_to_add = await client.chat_completion(_request(START))
        assert isinstance(nothing_to_add, ProviderError)
        assert len(server.calls) == 1
        still = await client.chat_completion(_request(JOINS["sent meanwhile"]))
        assert isinstance(still, ProviderError) and "must alternate" in still.message
        assert len(server.calls) == 3
        # What did not help is not kept.
        await client.chat_completion(_request(JOINS["sent meanwhile"]))
        assert LINE not in server.calls[3].body["messages"]


async def test_a_chat_with_a_message_sent_meanwhile_goes_on(tmp_path: Path) -> None:
    server = _Alternating(*[_answer("Hello.")] * 2)
    async with _loop(tmp_path, server, before=JOINS["a later turn"][:-1]) as session:
        for n, text in enumerate(["thanks", "bye"], start=1):
            await session.add_user_message(text)
            await wait_for_turn(session, n)
        assert [turn.failed for turn in _of(session, TurnComplete)] == [False, False]
        # The line is on the wire only, not in the chat.
        assert all(m.content != STILL_AT_WORK for m in session.conversation)
