"""Recover from a "too big" refusal instead of failing the turn (TD-5456).

A host refuses a request as too big with an HTTP 413 (``context_length_exceeded``)
or a window-naming HTTP 400 (``context_overflow``). The loop shrinks the request
and sends it again, twice at most; the session keeps an image cap and a smaller
window per model; and the shrunk conversation is the one saved, so the next
message does not hit the same refusal. Every loop test uses MockProvider.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from tests.test_loop import mock_factory, wait_for_turn
from tests.test_read_tools import make_dispatcher
from tstd.compaction import budget_threshold, estimate_tokens
from tstd.config import CompactionConfig, ModelConfig, Preset, TierConfig
from tstd.context.tokens import HeuristicTokenCounter
from tstd.context_fit import SHRUNK_NOTE
from tstd.loop import agent_loop
from tstd.mock import MockProvider, Script
from tstd.protocol import AssistantDelta, ContextCompacted
from tstd.provider import (
    ChatCompletionRequest,
    ChatMessage,
    FunctionCall,
    ProviderError,
    StreamChunk,
)
from tstd.provider import ToolCall as ProviderToolCall
from tstd.router import TierRouter
from tstd.session import Session, SessionRunner
from tstd.size_recovery import (
    IMAGES_AFTER_REFUSAL,
    LEARNED_SHARE,
    MIN_LEARNED_BUDGET,
    SizeLimits,
    count_images,
    shrink_after_refusal,
)

_COUNTER = HeuristicTokenCounter()
_PNG = "data:image/png;base64," + "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ" * 40


def _tier(
    context_window: int = 1_048_576, max_output_tokens: int = 32768, slug: str = "gateway-model"
) -> TierConfig:
    return TierConfig(
        slug=slug,
        base_url="http://mock.local/v1",
        input_price=0.0,
        output_price=0.0,
        cache_read_price=0.0,
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        vision=True,
    )


def _config(context_window: int = 1_048_576, max_output_tokens: int = 32768) -> ModelConfig:
    def tier() -> TierConfig:
        return _tier(context_window, max_output_tokens)

    return ModelConfig(
        presets={"test": Preset(brain=tier(), worker=tier(), validator=tier())},
        active_preset="test",
        compaction=CompactionConfig(summary="extractive"),
    )


def _image_result(call_id: str, name: str) -> ChatMessage:
    content: list[dict[str, Any]] = [
        {"type": "text", "text": f"Image: {name} (image/png)"},
        {"type": "image_url", "image_url": {"url": _PNG}},
    ]
    return ChatMessage(role="tool", content=content, tool_call_id=call_id)


def _screenshot_turn(shots: int) -> list[ChatMessage]:
    """An earlier turn that read *shots* screenshots, as the failing chats did."""
    calls = [
        ProviderToolCall(
            id=f"shot{index}",
            type="function",
            function=FunctionCall(name="fs_read", arguments=f'{{"path": "s{index}.png"}}'),
        )
        for index in range(shots)
    ]
    messages: list[ChatMessage] = [
        ChatMessage(role="user", content="Build the page and check how it looks"),
        ChatMessage(role="assistant", content=None, tool_calls=calls),
    ]
    messages += [_image_result(f"shot{index}", f"s{index}.png") for index in range(shots)]
    messages.append(ChatMessage(role="assistant", content="The page looks right."))
    return messages


def _long_history(turns: int, chars: int) -> list[ChatMessage]:
    messages: list[ChatMessage] = []
    for index in range(turns):
        messages.append(ChatMessage(role="user", content=f"question {index}"))
        messages.append(ChatMessage(role="assistant", content=f"answer {index} " + "x" * chars))
    return messages


def _refusal(code: str = "context_length_exceeded", status: int = 413) -> Script:
    return Script(kind="error", error_code=code, status_code=status, content="Request too large")


class _Recording(MockProvider):
    """MockProvider that notes what each request carried when it was sent.

    The loop trims messages in place after a refusal, so the request objects
    the mock keeps would show the trimmed state, not what went out.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.sent_images: list[int] = []
        self.sent_tokens: list[int] = []

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        self.sent_images.append(count_images(request.messages))
        self.sent_tokens.append(estimate_tokens(list(request.messages), _COUNTER)[0])
        async for item in super().chat_completion_stream(request):
            yield item


async def _run(
    session: Session, mock: MockProvider, config: ModelConfig, workspace: Path
) -> SessionRunner:
    dispatcher = make_dispatcher(workspace)
    router = TierRouter(lead_turns=8)
    runner = SessionRunner(
        session,
        loop_factory=lambda s: agent_loop(
            s,
            router,
            mock_factory(mock),
            config,
            tool_registry=dispatcher.registry,
            tool_dispatcher=dispatcher,
        ),
    )
    await runner.start()
    return runner


def _shown(session: Session) -> str:
    return "".join(
        event.delta for event in session.event_log.all_events if isinstance(event, AssistantDelta)
    )


def _size_rows(session: Session) -> list[ContextCompacted]:
    return [
        event
        for event in session.event_log.all_events
        if isinstance(event, ContextCompacted) and event.trigger == "size_refusal"
    ]


# ── Limits ──────────────────────────────────────────────────────────────


def test_learned_window_budgets_a_share_of_the_refused_request() -> None:
    tier = _tier()
    limits = SizeLimits()
    limits.learn_window(tier, 120_000)
    budget = budget_threshold(limits.tier(tier))
    assert abs(budget - int(120_000 * LEARNED_SHARE)) <= 1
    assert limits.tier(tier).max_output_tokens == tier.max_output_tokens


def test_learned_window_only_goes_down() -> None:
    tier = _tier()
    limits = SizeLimits()
    first = limits.learn_window(tier, 100_000)
    assert limits.learn_window(tier, 400_000) == first
    assert limits.learn_window(tier, 50_000) < first


def test_learned_window_never_exceeds_the_configured_one() -> None:
    tier = _tier(context_window=32768, max_output_tokens=4096)
    limits = SizeLimits()
    assert limits.learn_window(tier, 10_000_000) == 32768
    assert limits.tier(tier) is tier


def test_learned_budget_has_a_floor() -> None:
    tier = _tier()
    limits = SizeLimits()
    limits.learn_window(tier, 10)
    assert budget_threshold(limits.tier(tier)) >= MIN_LEARNED_BUDGET


def test_a_window_belongs_to_one_model() -> None:
    limits = SizeLimits()
    limits.learn_window(_tier(), 100_000)
    other = _tier(slug="another-model")
    assert limits.tier(other) is other


def test_learned_image_cap_replaces_unlimited_but_never_raises_a_cap() -> None:
    limits = SizeLimits()
    assert limits.images(-1) == -1
    limits.image_cap = IMAGES_AFTER_REFUSAL
    assert limits.images(-1) == IMAGES_AFTER_REFUSAL
    assert limits.images(3) == IMAGES_AFTER_REFUSAL
    assert limits.images(0) == 0


# ── Shrink steps ────────────────────────────────────────────────────────


def test_first_shrink_keeps_only_the_newest_image() -> None:
    messages = _screenshot_turn(3)
    limits = SizeLimits()
    step = shrink_after_refusal(messages, _tier(), _COUNTER, None, limits, attempt=1)
    assert step.images_removed == 2
    assert step.learned_window is None
    assert count_images(messages) == 1
    newest = messages[-2]
    assert isinstance(newest.content, list)
    assert any(part.get("type") == "image_url" for part in newest.content)
    assert limits.image_cap == 1
    assert limits.windows == {}


def test_second_shrink_drops_every_image_and_learns_a_window() -> None:
    messages = _screenshot_turn(3)
    limits = SizeLimits()
    shrink_after_refusal(messages, _tier(), _COUNTER, None, limits, attempt=1)
    step = shrink_after_refusal(messages, _tier(), _COUNTER, None, limits, attempt=2)
    assert step.images_removed == 1
    assert count_images(messages) == 0
    assert step.learned_window is not None
    assert limits.tier(_tier()).context_window == step.learned_window


def test_a_text_only_refusal_learns_a_window_first() -> None:
    messages = _long_history(3, 4000)
    limits = SizeLimits()
    step = shrink_after_refusal(messages, _tier(), _COUNTER, None, limits, attempt=1)
    assert step.images_removed == 0
    assert step.learned_window is not None
    assert limits.image_cap is None


# ── Loop ────────────────────────────────────────────────────────────────


async def test_a_413_with_screenshots_recovers_and_the_next_message_fits(tmp_path: Path) -> None:
    config = _config()
    mock = _Recording(
        sequences={
            "gateway-model": [
                _refusal(),
                Script(kind="stream", content="Done."),
                Script(kind="stream", content="Still here."),
            ]
        }
    )
    session = Session(str(tmp_path))
    session.conversation.extend(_screenshot_turn(4))
    runner = await _run(session, mock, config, tmp_path)
    try:
        await session.add_user_message("Continue")
        first = await wait_for_turn(session, 1, 15.0)
        await session.add_user_message("And now?")
        second = await wait_for_turn(session, 2, 15.0)
    finally:
        await runner.cancel()

    assert first.failed is False
    assert second.failed is False
    assert mock.sent_images[0] == 4
    assert mock.sent_images[1] <= 1
    assert mock.sent_images[2] <= 1
    rows = _size_rows(session)
    assert len(rows) == 1
    assert rows[0].dropped_messages == 3
    assert count_images(session.conversation) <= 1
    assert session.size_limits.image_cap == 1


async def test_a_text_only_400_compacts_to_the_learned_window(tmp_path: Path) -> None:
    config = _config(context_window=65536, max_output_tokens=4096)
    mock = _Recording(
        sequences={
            "gateway-model": [
                _refusal("context_overflow", 400),
                Script(kind="stream", content="Done."),
            ]
        }
    )
    session = Session(str(tmp_path))
    session.conversation.extend(_long_history(6, 24_000))
    runner = await _run(session, mock, config, tmp_path)
    try:
        await session.add_user_message("Summarize where we are")
        turn = await wait_for_turn(session, 1, 15.0)
    finally:
        await runner.cancel()

    assert turn.failed is False
    assert len(mock.sent_tokens) == 2
    refused, resent = mock.sent_tokens
    assert resent <= refused * LEARNED_SHARE
    assert len(_size_rows(session)) == 1
    compactions = [
        event
        for event in session.event_log.all_events
        if isinstance(event, ContextCompacted) and event.trigger == "auto"
    ]
    assert compactions
    assert session.size_limits.windows


async def test_a_refusal_that_never_clears_fails_after_two_shrinks(tmp_path: Path) -> None:
    # Screenshots read in this turn: unanswered, so the first shrink keeps
    # the newest one for the model to see, and the second drops it too.
    for index in range(3):
        (tmp_path / f"s{index}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 8)
    batch = tuple(("fs_read", f'{{"path": "s{index}.png"}}') for index in range(3))
    config = _config()
    mock = _Recording(
        sequences={
            "gateway-model": [
                Script(kind="tool_call", tool_batch=batch),
                _refusal(),
                _refusal(),
                _refusal(),
            ]
        }
    )
    session = Session(str(tmp_path))
    runner = await _run(session, mock, config, tmp_path)
    try:
        await session.add_user_message("Check how the page looks")
        turn = await wait_for_turn(session, 1, 15.0)
    finally:
        await runner.cancel()

    assert turn.failed is True
    assert turn.error_code == "context_length_exceeded"
    assert mock.sent_images == [0, 3, 1, 0]
    assert len(_size_rows(session)) == 2
    assert SHRUNK_NOTE in _shown(session)
    assert count_images(session.conversation) == 0


async def test_an_answered_screenshot_goes_once_a_refusal_set_the_cap(tmp_path: Path) -> None:
    # A capped session shows a tool's image once, in the request right
    # after it (TD-4705 behaviour), so screenshots the model already
    # answered in an earlier turn go too.
    config = _config()
    mock = _Recording(
        sequences={"gateway-model": [_refusal(), Script(kind="stream", content="Done.")]}
    )
    session = Session(str(tmp_path))
    session.conversation.extend(_screenshot_turn(3))
    runner = await _run(session, mock, config, tmp_path)
    try:
        await session.add_user_message("Continue")
        turn = await wait_for_turn(session, 1, 15.0)
    finally:
        await runner.cancel()

    assert turn.failed is False
    assert mock.sent_images == [3, 0]
