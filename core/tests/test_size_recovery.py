"""Recover from a "too big" refusal instead of failing the turn (TD-5456).

A host refuses a request as too big with an HTTP 413 (``context_length_exceeded``)
or a window-naming HTTP 400 (``context_overflow``). The loop shrinks the request
and sends it again, twice at most; the session keeps an image byte budget and a
smaller window per model; and the shrunk conversation is the one saved, so the
next message does not hit the same refusal. Images are made smaller before any
is dropped, and the newest two always stay (TD-5480). Every loop test uses
MockProvider.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.test_image_fit import png_url, screenshot_png
from tests.test_loop import mock_factory, wait_for_turn
from tests.test_read_tools import make_dispatcher
from tstd.compaction import budget_threshold, estimate_tokens
from tstd.config import CompactionConfig, ModelConfig, Preset, TierConfig
from tstd.context.tokens import HeuristicTokenCounter
from tstd.context_fit import SHRUNK_NOTE
from tstd.image_fit import KEEP_NEWEST, image_bytes
from tstd.loop import agent_loop
from tstd.mock import MockProvider, Script
from tstd.protocol import AssistantDelta, AssistantRetract, ContextCompacted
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
    LEARNED_SHARE,
    MIN_LEARNED_BUDGET,
    SizeLimits,
    count_images,
    shrink_after_refusal,
)
from tstd.tools.pictures import LARGE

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


def _image_result(call_id: str, name: str, url: str = _PNG) -> ChatMessage:
    content: list[dict[str, Any]] = [
        {"type": "text", "text": f"Image: {name} (image/png)"},
        {"type": "image_url", "image_url": {"url": url}},
    ]
    return ChatMessage(role="tool", content=content, tool_call_id=call_id)


def _urls(messages: list[ChatMessage]) -> list[str]:
    return [
        part["image_url"]["url"]
        for message in messages
        if isinstance(message.content, list)
        for part in message.content
        if part.get("type") == "image_url"
    ]


def _screenshot_turn(shots: int, url: str = _PNG) -> list[ChatMessage]:
    """An earlier turn that read *shots* screenshots, as the failing chats did.

    The default image cannot be decoded, so it can only be dropped; pass a
    real one (``png_url()``) for images that can be made smaller.
    """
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
    messages += [_image_result(f"shot{index}", f"s{index}.png", url) for index in range(shots)]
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
        self.sent_bytes: list[int] = []
        self.sent_urls: list[list[str]] = []
        self.sent_tokens: list[int] = []

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        self.sent_images.append(count_images(request.messages))
        self.sent_bytes.append(image_bytes(request.messages))
        self.sent_urls.append(_urls(list(request.messages)))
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


def test_a_learned_window_counts_the_reply_room_that_was_asked_for() -> None:
    tier = _tier(context_window=262_144, max_output_tokens=4096)
    # A short chat that asked for 131,072 tokens of reply was refused for those.
    window = SizeLimits().learn_window(tier, 425, reply_room=131_072)
    assert window == int((425 + 131_072) * LEARNED_SHARE)
    # Room at the tier's own limit is what the plain lesson already leaves free.
    plain = SizeLimits().learn_window(tier, 100_000)
    assert SizeLimits().learn_window(tier, 100_000, reply_room=4096) == plain
    # What fitted next to a long prompt never makes the lesson smaller.
    assert SizeLimits().learn_window(tier, 100_000, reply_room=8192) >= plain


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


def test_learned_image_budget_is_a_share_of_the_refused_images_and_only_goes_down() -> None:
    tier = _tier()
    limits = SizeLimits()
    assert limits.image_budget(tier) is None
    first = limits.learn_image_budget(tier, 32_000_000)
    assert first == int(32_000_000 * LEARNED_SHARE)
    assert limits.image_budget(tier) == first
    assert limits.learn_image_budget(tier, 64_000_000) == first
    assert limits.learn_image_budget(tier, 1_000_000) < first
    assert limits.image_budget(_tier(slug="another-model")) is None


def test_a_further_refusal_takes_its_share_of_the_image_budget_not_of_the_small_copies() -> None:
    tier = _tier()
    limits = SizeLimits()
    first = limits.learn_image_budget(tier, 32_000_000)
    # The step after it left 2 MB of images, and the text is still too long. A
    # share of those 2 MB would have no room for a single new screenshot.
    second = limits.learn_image_budget(tier, 2_000_000)
    assert second == int(first * LEARNED_SHARE)
    assert limits.learn_image_budget(tier, 2_000_000) == int(second * LEARNED_SHARE)


# ── Shrink steps ────────────────────────────────────────────────────────


async def test_a_refusal_with_many_screenshots_keeps_them_all_and_shrinks_the_oldest() -> None:
    # The measured case: 14 full-size screenshots refused as too big.
    messages = _screenshot_turn(14, png_url())
    before = _urls(messages)
    sent = image_bytes(messages)
    limits = SizeLimits()
    step = await shrink_after_refusal(messages, _tier(), _COUNTER, None, limits, attempt=1)
    after = _urls(messages)
    assert step.images_removed == 0
    assert step.images_shrunk == 14 - KEEP_NEWEST
    assert step.learned_window is None
    assert limits.windows == {}
    assert len(after) == 14
    assert image_bytes(messages) <= sent * LEARNED_SHARE
    assert step.image_budget == limits.image_budget(_tier()) == int(sent * LEARNED_SHARE)
    shrunk = step.images_shrunk
    assert all(url.startswith("data:image/jpeg") for url in after[:shrunk])
    # Oldest first: the newest, a before and an after, stay full size.
    assert after[shrunk:] == before[shrunk:]
    assert after[-KEEP_NEWEST:] == before[-KEEP_NEWEST:]


async def test_a_refusal_with_images_that_cannot_shrink_keeps_the_newest_two() -> None:
    messages = _screenshot_turn(3)
    limits = SizeLimits()
    first = await shrink_after_refusal(messages, _tier(), _COUNTER, None, limits, attempt=1)
    assert first.images_removed == 1
    assert first.learned_window is None
    assert count_images(messages) == 2
    second = await shrink_after_refusal(messages, _tier(), _COUNTER, None, limits, attempt=2)
    assert second.images_removed == 0
    assert count_images(messages) == KEEP_NEWEST
    assert second.learned_window is not None
    assert limits.tier(_tier()).context_window == second.learned_window
    # The oldest went; the newest two, a before and an after, stayed.
    assert isinstance(messages[2].content, str)
    assert isinstance(messages[3].content, list)
    assert isinstance(messages[4].content, list)


async def test_a_refusal_with_one_image_that_cannot_shrink_learns_a_window() -> None:
    messages = _screenshot_turn(1)
    limits = SizeLimits()
    step = await shrink_after_refusal(messages, _tier(), _COUNTER, None, limits, attempt=1)
    assert step.images_removed == 0
    assert count_images(messages) == 1
    assert step.learned_window is not None


async def test_a_text_only_refusal_learns_a_window_first() -> None:
    messages = _long_history(3, 4000)
    limits = SizeLimits()
    step = await shrink_after_refusal(messages, _tier(), _COUNTER, None, limits, attempt=1)
    assert step.images_removed == 0
    assert step.learned_window is not None
    assert limits.image_budgets == {}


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
    session.conversation.extend(_screenshot_turn(4, png_url()))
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
    # Every screenshot is still sent, smaller: none was dropped.
    assert mock.sent_images == [4, 4, 4]
    budget = int(mock.sent_bytes[0] * LEARNED_SHARE)
    assert session.size_limits.image_budget(_tier()) == budget
    assert mock.sent_bytes[1] <= budget
    assert mock.sent_bytes[2] <= budget
    rows = _size_rows(session)
    assert len(rows) == 1
    # The row says what happened to the images: two made smaller, none removed.
    assert (rows[0].images_shrunk, rows[0].dropped_messages) == (2, 0)
    assert count_images(session.conversation) == 4
    assert image_bytes(session.conversation) <= budget


async def test_the_learned_budget_shrinks_a_new_screenshot_instead_of_dropping_one(
    tmp_path: Path,
) -> None:
    # Small enough that the tool's result carries it as it was read (TD-5595).
    shot = screenshot_png(600, 300)
    assert len(shot) < LARGE
    (tmp_path / "after.png").write_bytes(shot)
    config = _config()
    mock = _Recording(
        sequences={
            "gateway-model": [
                _refusal(),
                Script(kind="stream", content="Done."),
                Script(
                    kind="tool_call", tool_name="fs_read", tool_arguments='{"path": "after.png"}'
                ),
                Script(kind="stream", content="The page looks right."),
            ]
        }
    )
    session = Session(str(tmp_path))
    session.conversation.extend(_screenshot_turn(4, png_url(shot)))
    runner = await _run(session, mock, config, tmp_path)
    try:
        await session.add_user_message("Continue")
        await wait_for_turn(session, 1, 15.0)
        await session.add_user_message("Take another screenshot and compare")
        turn = await wait_for_turn(session, 2, 15.0)
    finally:
        await runner.cancel()

    assert turn.failed is False
    budget = session.size_limits.image_budget(_tier())
    assert budget is not None
    # The new full-size screenshot would put the request over the budget:
    # an older one was made smaller, nothing was dropped, and the request
    # went without a second refusal.
    assert mock.sent_bytes[2] + len(png_url(shot)) > budget
    assert mock.sent_images[3] == 5
    assert mock.sent_bytes[3] <= budget
    assert len(_size_rows(session)) == 1
    shrunk_before = sum(url.startswith("data:image/jpeg") for url in mock.sent_urls[2])
    shrunk_after = sum(url.startswith("data:image/jpeg") for url in mock.sent_urls[3])
    assert shrunk_after > shrunk_before
    # The newest, the one the model just took, is sent as it was read.
    assert mock.sent_urls[3][-1] == png_url(shot)


async def test_a_chat_with_no_refusal_sends_its_images_as_they_are(tmp_path: Path) -> None:
    config = _config()
    mock = _Recording(sequences={"gateway-model": [Script(kind="stream", content="Done.")]})
    session = Session(str(tmp_path))
    session.conversation.extend(_screenshot_turn(14, png_url()))
    before = _urls(session.conversation)
    runner = await _run(session, mock, config, tmp_path)
    try:
        await session.add_user_message("Continue")
        turn = await wait_for_turn(session, 1, 15.0)
    finally:
        await runner.cancel()

    assert turn.failed is False
    assert mock.sent_urls == [before]
    assert session.size_limits.image_budgets == {}
    assert _urls(session.conversation) == before


@pytest.mark.usefixtures("either_gate")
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


def _thinks_to_cap() -> Script:
    """A reply that spent its whole output limit thinking (TD-5233)."""
    return Script(kind="stream", reasoning="Weighing every option", finish_reason="length")


@pytest.mark.parametrize(
    ("code", "status"), [("context_overflow", 400), ("context_length_exceeded", 413)]
)
@pytest.mark.usefixtures("either_gate")
async def test_a_larger_reply_limit_refused_as_too_large_shrinks_the_chat(
    tmp_path: Path, code: str, status: int
) -> None:
    # A long chat: the reply spent its output limit thinking, and the request
    # with a larger one did not fit. That refusal was hidden behind the first
    # reply, so the chat was never shrunk and the turn failed.
    config = _config(context_window=65536, max_output_tokens=4096)
    mock = _Recording(
        sequences={
            "gateway-model": [
                _thinks_to_cap(),
                _refusal(code, status),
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

    assert (turn.failed, turn.error_code) == (False, None)
    first, larger, again = (call.max_tokens for call in mock.calls)
    assert first == again == 4096
    assert larger is not None and larger >= 2 * 4096
    sent, refused, resent = mock.sent_tokens
    assert sent == refused
    assert resent <= refused * LEARNED_SHARE
    assert len(_size_rows(session)) == 1
    withdrawn = [e for e in session.event_log.all_events if isinstance(e, AssistantRetract)]
    assert [e.reason for e in withdrawn] == ["output_cap_thinking"]
    assert _shown(session) == "Done."


async def test_the_shrunk_chat_may_ask_for_the_larger_limit_again(tmp_path: Path) -> None:
    config = _config(context_window=65536, max_output_tokens=4096)
    mock = _Recording(
        sequences={
            "gateway-model": [
                _thinks_to_cap(),
                _refusal("context_overflow", 400),
                _thinks_to_cap(),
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

    assert (turn.failed, turn.error_code) == (False, None)
    caps = [call.max_tokens or 0 for call in mock.calls]
    assert caps[0] == caps[2] == 4096
    assert caps[3] >= 2 * 4096
    # The room it asks for is that of the smaller window the refusal taught.
    assert mock.sent_tokens[3] + caps[3] < mock.sent_tokens[1] + caps[1]


async def test_a_short_chat_keeps_its_window_when_only_the_reply_room_was_too_large(
    tmp_path: Path,
) -> None:
    config = _config(context_window=262_144, max_output_tokens=4096)
    done = Script(kind="stream", content="Done.")
    refused = [_thinks_to_cap(), _refusal("context_overflow", 400), done]
    mock = _Recording(sequences={"gateway-model": refused})
    session = Session(str(tmp_path))
    runner = await _run(session, mock, config, tmp_path)
    try:
        await session.add_user_message("Which option?")
        turn = await wait_for_turn(session, 1, 15.0)
    finally:
        await runner.cancel()

    assert (turn.failed, turn.error_code) == (False, None)
    (window,) = session.size_limits.windows.values()
    asked = mock.sent_tokens[1] + (mock.calls[1].max_tokens or 0)
    # Under what was refused, and not a fraction of what this chat was given.
    assert asked // 2 < window < asked


async def test_a_larger_reply_limit_that_never_fits_ends_after_two_shrinks(
    tmp_path: Path,
) -> None:
    config = _config(context_window=65536, max_output_tokens=4096)
    refused = [_thinks_to_cap(), _refusal("context_overflow", 400)]
    mock = _Recording(sequences={"gateway-model": refused * 4})
    session = Session(str(tmp_path))
    session.conversation.extend(_long_history(6, 24_000))
    runner = await _run(session, mock, config, tmp_path)
    try:
        await session.add_user_message("Summarize where we are")
        turn = await wait_for_turn(session, 1, 15.0)
    finally:
        await runner.cancel()

    assert turn.failed is True
    assert len(_size_rows(session)) == 2
    assert len(mock.calls) <= 6


async def test_a_refusal_that_never_clears_fails_after_two_shrinks(tmp_path: Path) -> None:
    # Screenshots read in this turn that cannot be made smaller: the first
    # shrink drops the oldest, the second keeps the newest two.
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
    assert mock.sent_images == [0, 3, 2, 2]
    assert len(_size_rows(session)) == 2
    assert turn.failure is not None
    assert SHRUNK_NOTE in turn.failure.detail
    assert count_images(session.conversation) == KEEP_NEWEST


async def test_answered_screenshots_stay_after_a_refusal(tmp_path: Path) -> None:
    # Before TD-5480 a refusal capped the session at one image, which also
    # showed a tool's image only once, so screenshots the model had already
    # answered went and it could never set a before beside an after.
    config = _config()
    mock = _Recording(
        sequences={"gateway-model": [_refusal(), Script(kind="stream", content="Done.")]}
    )
    session = Session(str(tmp_path))
    session.conversation.extend(_screenshot_turn(3, png_url()))
    runner = await _run(session, mock, config, tmp_path)
    try:
        await session.add_user_message("Continue")
        turn = await wait_for_turn(session, 1, 15.0)
    finally:
        await runner.cancel()

    assert turn.failed is False
    assert mock.sent_images == [3, 3]
    assert mock.sent_bytes[1] < mock.sent_bytes[0]
