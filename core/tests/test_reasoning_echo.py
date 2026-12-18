"""A host that asks for the model's thinking back teaches the session to send it (TD-5476).

The 400 "The `reasoning_content` in the thinking mode must be passed back to
the API." turns the echo on for that model, for the rest of the session: the
running turn's tool-call steps carry ``reasoning_content`` from then on
(TD-5174, TD-5177's rule), and the refused call is sent once more. While
echo is off, each step's thinking is held in memory for the running turn
only, never sent or saved; the refusal fills it in, so the resend carries
it all. Another model or session is unchanged, and so is a tier set to
``echo_reasoning: true``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.test_cap_enforcement import make_echo_session
from tests.test_dispatch import start_loop, wait_for_turn
from tstd.boundary_config import BoundaryConfig
from tstd.compaction import estimate_tokens
from tstd.config import ModelConfig, Preset, TierConfig
from tstd.context.tokens import HeuristicTokenCounter
from tstd.mock import MockProvider, Script
from tstd.provider import (
    ChatCompletionRequest,
    ChatMessage,
    FunctionCall,
    ProviderClient,
    ProviderError,
    RetryConfig,
    StreamChunk,
    ToolCall,
)
from tstd.reasoning_echo import ReasoningEcho
from tstd.router import TierRouter
from tstd.session import Session
from tstd.session_persist import chat_message_to_dict
from tstd.size_recovery import model_key

FLAKY = "The `reasoning_content` in the thinking mode must be passed back to the API."
LEARNED = "the model's host asked for its thinking back; sending it from now on"
BRAIN = "test-brain"


def _tier(slug: str, *, echo: bool = False) -> TierConfig:
    return TierConfig(
        slug=slug,
        base_url="http://mock.local/v1",
        input_price=1.0,
        output_price=2.0,
        cache_read_price=0.5,
        context_window=100_000,
        max_output_tokens=1_000,
        echo_reasoning=echo,
    )


def _config(*, echo: bool = False) -> ModelConfig:
    return ModelConfig(
        presets={
            "test": Preset(
                brain=_tier(BRAIN, echo=echo),
                worker=_tier("test-worker"),
                validator=_tier("test-validator"),
            )
        },
        active_preset="test",
    )


def _step(message: str, thinking: str) -> Script:
    return Script(
        kind="tool_call",
        tool_name="echo",
        tool_arguments=f'{{"message": "{message}"}}',
        reasoning=thinking,
    )


def _call(call_id: str) -> ToolCall:
    return ToolCall(id=call_id, function=FunctionCall(name="echo", arguments="{}"))


_REFUSAL = Script(kind="error", status_code=400, error_code="bad_request", content=FLAKY)


def _sent_thinking(request: ChatCompletionRequest) -> list[str | None]:
    """``reasoning_content`` on each assistant tool-call step, as the wire carries it."""
    return [
        m.get("reasoning_content")
        for m in request.to_dict()["messages"]
        if m["role"] == "assistant" and m.get("tool_calls")
    ]


def _brain(mock: MockProvider) -> list[ChatCompletionRequest]:
    return [call for call in mock.calls if call.model == BRAIN]


async def _start(tmp_path: Path, mock: MockProvider, config: ModelConfig) -> tuple[Session, Any]:
    session, dispatcher = make_echo_session(tmp_path, BoundaryConfig())
    runner = await start_loop(
        session, TierRouter(lead_turns=80), mock, config, dispatcher.registry, dispatcher
    )
    return session, runner


def _learned(caplog: pytest.LogCaptureFixture) -> int:
    return sum(1 for r in caplog.records if r.getMessage() == LEARNED)


# ── the session's memory of it ─────────────────────────────────────────


class TestReasoningEcho:
    def test_the_refusal_teaches_one_model_once(self) -> None:
        echo = ReasoningEcho()
        brain, worker = _tier(BRAIN), _tier("test-worker")
        assert echo.echoes(brain) is False
        assert echo.learn(brain) is True
        assert echo.learn(brain) is False
        assert echo.echoes(brain) is True
        assert echo.echoes(worker) is False
        assert echo.learned == {model_key(brain)}

    def test_the_same_slug_on_another_host_is_another_model(self) -> None:
        echo = ReasoningEcho()
        echo.learn(_tier(BRAIN))
        assert echo.echoes(_tier(BRAIN).model_copy(update={"base_url": "http://b/v1"})) is False

    def test_a_configured_echo_is_unchanged(self) -> None:
        echo = ReasoningEcho()
        configured = _tier(BRAIN, echo=True)
        assert echo.echoes(configured) is True
        assert echo.learn(configured) is False
        assert echo.learned == set()


# ── through the loop ───────────────────────────────────────────────────


async def test_the_refusal_turns_echo_on_and_later_requests_keep_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    mock = MockProvider(
        sequences={
            BRAIN: [
                _step("one", "R1 plan"),
                _REFUSAL,
                _step("two", "R2 plan"),
                Script(kind="stream", content="Done."),
                _step("three", "R3 plan"),
                Script(kind="stream", content="Done again."),
            ]
        }
    )
    with caplog.at_level(logging.INFO, logger="tstd.loop"):
        session, runner = await _start(tmp_path, mock, _config())
        await session.add_user_message("build it")
        turn = await wait_for_turn(session, 1, 8.0)
        assert turn.failed is False
        calls = _brain(mock)
        assert len(calls) == 4
        refused, resent, after = calls[1], calls[2], calls[3]
        # Step 1 ran before echo was on: its thinking was held, not sent.
        assert _sent_thinking(refused) == [None]
        # The refusal fills it in, so the first resend carries it.
        assert _sent_thinking(resent) == ["R1 plan"]
        assert _sent_thinking(after) == ["R1 plan", "R2 plan"]
        assert session.reasoning_echo.learned == {"http://mock.local/v1|test-brain"}

        # The echoed thinking is counted in the estimate (TD-5174, TD-5177).
        counter = HeuristicTokenCounter()
        bare = [replace(m, reasoning_content=None) for m in session.conversation]
        assert estimate_tokens(session.conversation, counter)[0] > estimate_tokens(bare, counter)[0]

        # The next turn keeps it; the earlier turn's thinking stays home.
        await session.add_user_message("and the rest")
        second = await wait_for_turn(session, 2, 8.0)
        assert second.failed is False
        assert _sent_thinking(_brain(mock)[-1]) == [None, None, "R3 plan"]
        # Logged once, however long the session goes on echoing.
        assert _learned(caplog) == 1
        await runner.cancel()


async def test_nothing_extra_is_sent_or_saved_without_the_refusal(tmp_path: Path) -> None:
    mock = MockProvider(
        sequences={
            BRAIN: [
                _step("one", "R1 plan"),
                _step("two", "R2 plan"),
                Script(kind="stream", content="Done."),
            ]
        }
    )
    session, runner = await _start(tmp_path, mock, _config())
    await session.add_user_message("build it")
    turn = await wait_for_turn(session, 1, 8.0)
    assert turn.failed is False
    assert [_sent_thinking(call) for call in _brain(mock)] == [[], [None], [None, None]]
    # What saving writes carries none of it, and the estimate counts none.
    assert not any("reasoning_content" in chat_message_to_dict(m) for m in session.conversation)
    assert all(m.reasoning_content is None for m in session.conversation)
    # The turn ended, and its held thinking went with it.
    assert session.reasoning_echo.held == {}
    await runner.cancel()


def test_a_fill_reaches_only_the_running_turn() -> None:
    echo = ReasoningEcho()
    echo.step(_tier(BRAIN), "old", [_call("c0")])
    echo.step(_tier(BRAIN), "new", [_call("c1")])
    messages = [
        ChatMessage(role="user", content="first"),
        ChatMessage(role="assistant", tool_calls=[_call("c0")]),
        ChatMessage(role="tool", content="ok", tool_call_id="c0"),
        ChatMessage(role="user", content="second"),
        ChatMessage(role="assistant", tool_calls=[_call("c1")]),
    ]
    assert echo.fill(messages) == 1
    assert [m.reasoning_content for m in messages] == [None, None, None, None, "new"]
    assert echo.held == {}


async def test_another_session_is_unaffected(tmp_path: Path) -> None:
    first = MockProvider(
        sequences={BRAIN: [_step("one", "R1"), _REFUSAL, Script(kind="stream", content="ok")]}
    )
    taught, runner = await _start(tmp_path / "a", first, _config())
    await taught.add_user_message("go")
    await wait_for_turn(taught, 1, 8.0)
    assert taught.reasoning_echo.echoes(_tier(BRAIN)) is True
    # The same session's other models are not taught.
    assert taught.reasoning_echo.echoes(_tier("test-worker")) is False
    await runner.cancel()

    second = MockProvider(
        sequences={BRAIN: [_step("one", "R1"), Script(kind="stream", content="ok")]}
    )
    fresh, runner = await _start(tmp_path / "b", second, _config())
    await fresh.add_user_message("go")
    await wait_for_turn(fresh, 1, 8.0)
    assert _sent_thinking(_brain(second)[-1]) == [None]
    assert fresh.reasoning_echo.learned == set()
    await runner.cancel()


async def test_a_configured_echo_is_unchanged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    mock = MockProvider(sequences={BRAIN: [_step("one", "R1 plan"), _REFUSAL]})
    with caplog.at_level(logging.INFO, logger="tstd.loop"):
        session, runner = await _start(tmp_path, mock, _config(echo=True))
        await session.add_user_message("build it")
        turn = await wait_for_turn(session, 1, 8.0)
        calls = _brain(mock)
        # It already sent the thinking; the refusal adds no extra send.
        assert len(calls) == 2
        assert _sent_thinking(calls[1]) == ["R1 plan"]
        assert turn.failed is True
        assert turn.error_code == "bad_request"
        assert session.reasoning_echo.learned == set()
        assert _learned(caplog) == 0
        await runner.cancel()


class _RetriedProvider(MockProvider):
    """A provider whose retry got past the refusal on the first call."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.told = False

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        if not self.told and request.on_retry is not None:
            self.told = True
            request.on_retry(
                ProviderError(code="bad_request", message=FLAKY, status_code=400, retryable=True)
            )
        async for chunk in super().chat_completion_stream(request):
            yield chunk


async def test_a_refusal_a_retry_got_past_still_teaches(tmp_path: Path) -> None:
    mock = _RetriedProvider(
        sequences={
            BRAIN: [
                _step("one", "R1 plan"),
                _step("two", "R2 plan"),
                Script(kind="stream", content="Done."),
            ]
        }
    )
    session, runner = await _start(tmp_path, mock, _config())
    await session.add_user_message("build it")
    turn = await wait_for_turn(session, 1, 8.0)
    assert turn.failed is False
    calls = _brain(mock)
    # The call went through, so no extra send; its own step already echoes.
    assert len(calls) == 3
    assert _sent_thinking(calls[1]) == ["R1 plan"]
    assert _sent_thinking(calls[2]) == ["R1 plan", "R2 plan"]
    await runner.cancel()


async def test_another_error_teaches_nothing(tmp_path: Path) -> None:
    other = Script(
        kind="error", status_code=400, error_code="bad_request", content="Unsupported parameter"
    )
    mock = MockProvider(sequences={BRAIN: [_step("one", "R1"), other]})
    session, runner = await _start(tmp_path, mock, _config())
    await session.add_user_message("go")
    turn = await wait_for_turn(session, 1, 8.0)
    assert turn.failed is True
    assert len(_brain(mock)) == 2
    assert session.reasoning_echo.learned == set()
    await runner.cancel()


# ── the provider tells of each refusal it retries ──────────────────────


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
    body = (
        'data: {"id":"c1","choices":[{"index":0,"delta":{"content":"ok"},'
        '"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
    )
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


@pytest.mark.parametrize("stream", [False, True])
async def test_the_provider_tells_of_each_retried_error(stream: bool) -> None:
    responses = iter(
        [
            httpx.Response(400, json={"error": {"message": FLAKY}}),
            httpx.Response(503, json={"error": {"message": "busy"}}),
            _answer(stream),
        ]
    )
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: next(responses)))
    client = ProviderClient(
        "http://127.0.0.1:9/v1",
        None,
        client=http,
        retry_config=RetryConfig(max_retries=5, initial_delay=0.001, jitter_factor=0.0),
    )
    heard: list[ProviderError] = []
    request = ChatCompletionRequest(
        model="m", messages=[ChatMessage(role="user", content="hi")], on_retry=heard.append
    )
    if stream:
        chunks = [c async for c in client.chat_completion_stream(request)]
        assert not any(isinstance(c, ProviderError) for c in chunks)
    else:
        assert not isinstance(await client.chat_completion(request), ProviderError)
    assert [(e.status_code, FLAKY in e.message) for e in heard] == [(400, True), (503, False)]
    # Never sent.
    assert "on_retry" not in request.to_dict()
