"""A long turn folds its older steps into one note (TD-5460).

The fold keeps the request, the person's mid-turn messages, the task list
and the latest steps; it never parts a call from its results; it is told
to the model before it happens, shown on the timeline, and a setting turns
it off. Every loop test uses MockProvider.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from tests.test_loop import mock_factory, wait_for_turn
from tests.test_read_tools import make_dispatcher
from tstd.chat_history_rows import newest_rows
from tstd.compaction import budget_threshold, estimate_tokens, window_user_turns
from tstd.compaction_text import FOLD_HEADER, is_fold, is_summary
from tstd.config import CompactionConfig, ModelConfig, Preset, TierConfig
from tstd.context.tokens import HeuristicTokenCounter
from tstd.loop import agent_loop
from tstd.mock import MockProvider, Script
from tstd.preset_overrides import CompactionOverride
from tstd.protocol import ContextCompacted, TaskListItem
from tstd.provider import (
    ChatCompletionRequest,
    ChatMessage,
    FunctionCall,
    ProviderError,
    StreamChunk,
    wire_messages,
)
from tstd.provider import ToolCall as ProviderToolCall
from tstd.router import TierRouter
from tstd.session import Session, SessionRunner
from tstd.session_persist import chat_message_from_dict, chat_message_to_dict
from tstd.size_recovery import count_images
from tstd.task_list import branch_task_list, fold_summary
from tstd.turn_fold import (
    FOLD_KEEP_STEPS,
    FOLD_MIN_STEPS,
    PRE_FOLD_SHARE,
    fold_long_turn,
    fold_point,
    plan_fold,
)

_COUNTER = HeuristicTokenCounter()
_PNG = "data:image/png;base64," + "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ" * 40
_REQUEST = "Build the page, check every part of it, and fix what looks wrong."


def _tier(context_window: int = 1_048_576, max_output_tokens: int = 32_768) -> TierConfig:
    return TierConfig(
        slug="fold-model",
        base_url="http://mock.local/v1",
        input_price=0.0,
        output_price=0.0,
        cache_read_price=0.0,
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        vision=True,
    )


def _call(call_id: str, name: str = "fs_read", path: str = "page.html") -> ProviderToolCall:
    return ProviderToolCall(
        id=call_id,
        type="function",
        function=FunctionCall(name=name, arguments=json.dumps({"path": path})),
    )


def _step(index: int, chars: int = 4_000, *, image: bool = False) -> list[ChatMessage]:
    """One step: a reply with a call, then its result."""
    call_id = f"c{index}"
    content: Any = f"result {index} " + "x" * chars
    if image:
        content = [
            {"type": "text", "text": f"Image: shot{index}.png (image/png)"},
            {"type": "image_url", "image_url": {"url": _PNG}},
        ]
    return [
        ChatMessage(
            role="assistant",
            content=f"Step {index}: looking at part {index}.",
            tool_calls=[_call(call_id, path=f"part{index}.html")],
        ),
        ChatMessage(role="tool", content=content, tool_call_id=call_id),
    ]


def _turn(steps: int, chars: int = 4_000) -> list[ChatMessage]:
    """System prompt, an earlier turn, then a running turn of *steps* steps."""
    messages = [
        ChatMessage(role="system", content="You are a careful agent."),
        ChatMessage(role="user", content="An earlier question"),
        ChatMessage(role="assistant", content="An earlier answer"),
        ChatMessage(role="user", content=_REQUEST),
    ]
    for index in range(steps):
        messages += _step(index, chars)
    return messages


def _session(tmp_path: Path, messages: list[ChatMessage]) -> Session:
    session = Session(str(tmp_path))
    session.conversation.extend(messages)
    return session


async def _fold(session: Session, point: int, tier: TierConfig | None = None) -> None:
    await fold_long_turn(
        session,
        session.conversation,
        "brain",
        tier or _tier(),
        _COUNTER,
        None,
        fold_at_tokens=point,
    )


def _folds(session: Session) -> list[ContextCompacted]:
    return [
        event
        for event in session.event_log.all_events
        if isinstance(event, ContextCompacted) and event.trigger == "fold"
    ]


def _tokens(messages: list[ChatMessage]) -> int:
    return estimate_tokens(messages, _COUNTER)[0]


def _every_result_has_its_call(messages: list[ChatMessage]) -> bool:
    called: set[str] = set()
    for message in messages:
        for call in message.tool_calls or []:
            called.add(call.id)
        if message.role == "tool" and message.tool_call_id not in called:
            return False
    return True


def _just_under(messages: list[ChatMessage]) -> int:
    """A fold point the prompt has passed by a little."""
    return int(_tokens(messages) * 0.95)


async def _announced_then_folded(session: Session, point: int) -> None:
    await _fold(session, point)  # the note that a fold is coming
    await _fold(session, point)  # the fold


# ── The fold point ───────────────────────────────────────────────────────


def test_the_fold_point_is_the_setting_on_a_large_window() -> None:
    assert fold_point(200_000, _tier()) == 200_000


def test_a_small_window_folds_at_half_its_compaction_budget() -> None:
    small = _tier(context_window=65_536, max_output_tokens=16_384)
    assert fold_point(200_000, small) == budget_threshold(small) // 2


def test_zero_turns_folding_off() -> None:
    assert fold_point(0, _tier()) is None


def test_the_setting_defaults_to_200k_and_a_model_can_override_it() -> None:
    assert CompactionConfig().fold_at_tokens == 200_000
    assert CompactionOverride(fold_at_tokens=50_000).fold_at_tokens == 50_000


# ── Before the fold ──────────────────────────────────────────────────────


async def test_under_ninety_percent_nothing_changes(tmp_path: Path) -> None:
    messages = _turn(30)
    session = _session(tmp_path, messages)
    before = list(session.conversation)
    await _fold(session, int(_tokens(before) / PRE_FOLD_SHARE) + 1_000)
    assert session.conversation == before
    assert _folds(session) == []


async def test_the_model_is_told_once_before_the_fold(tmp_path: Path) -> None:
    session = _session(tmp_path, _turn(30))
    point = int(_tokens(session.conversation) / 0.95)  # at 95%: past 90%, short of the point
    await _fold(session, point)
    last = session.conversation[-1]
    assert last.role == "tool"
    assert "older steps will be folded" in str(last.content)
    assert "task_list" in str(last.content)
    await _fold(session, point)
    assert str(session.conversation[-1].content).count("older steps will be folded") == 1
    assert _folds(session) == []


async def test_a_turn_past_the_point_is_told_first_then_folds(tmp_path: Path) -> None:
    session = _session(tmp_path, _turn(30))
    point = _just_under(session.conversation)
    await _fold(session, point)
    assert _folds(session) == []
    assert "older steps will be folded" in str(session.conversation[-1].content)
    await _fold(session, point)
    assert len(_folds(session)) == 1


# ── The fold ─────────────────────────────────────────────────────────────


async def test_the_older_steps_fold_into_one_note_after_the_request(tmp_path: Path) -> None:
    session = _session(tmp_path, _turn(30))
    session.task_list = [
        TaskListItem(content="Build the page", status="done"),
        TaskListItem(content="Check the footer", status="in_progress"),
    ]
    point = _just_under(session.conversation)
    await _fold(session, point)  # the note that a fold is coming
    tokens_before = _tokens(session.conversation)
    await _fold(session, point)

    messages = session.conversation
    assert [m.content for m in messages[:4]] == [
        "You are a careful agent.",
        "An earlier question",
        "An earlier answer",
        _REQUEST,
    ]
    note = messages[4]
    assert is_fold(note)
    text = str(note.content)
    assert text.startswith(FOLD_HEADER)
    assert "Check the footer" in text  # the task list rides in it
    assert "part0.html" in text  # the folded steps' files, by path
    assert "Step 0: looking at part 0." in text  # what the model wrote
    tail = messages[5:]
    assert tail[0].role == "assistant"
    kept = sum(1 for m in tail if m.role == "assistant")
    assert 2 <= kept <= FOLD_KEEP_STEPS
    # Word for word; the newest result also carries the coming-fold note.
    assert tail[:-1] == _turn(30)[-2 * kept : -1]
    assert _every_result_has_its_call(messages)
    (row,) = _folds(session)
    assert row.tokens_before == tokens_before
    assert row.tokens_after == _tokens(messages)
    assert row.tokens_after < row.tokens_before
    assert row.kept_messages == len(messages)
    assert row.dropped_messages == 2 * (30 - kept)


async def test_the_note_reaches_the_host_as_part_of_the_one_system_message(
    tmp_path: Path,
) -> None:
    session = _session(tmp_path, _turn(30))
    await _announced_then_folded(session, _just_under(session.conversation))
    wire = wire_messages(session.conversation)
    assert [m.role for m in wire].count("system") == 1
    assert wire[0].role == "system"
    assert FOLD_HEADER in str(wire[0].content)
    assert any(m.role == "user" and m.content == _REQUEST for m in wire)


async def test_a_call_with_several_results_is_never_parted_from_them(tmp_path: Path) -> None:
    messages = _turn(0)
    for index in range(30):
        calls = [_call(f"a{index}"), _call(f"b{index}", path=f"other{index}.css")]
        messages.append(ChatMessage(role="assistant", content=None, tool_calls=calls))
        for call in calls:
            messages.append(ChatMessage(role="tool", content="y" * 3_000, tool_call_id=call.id))
    session = _session(tmp_path, messages)
    await _announced_then_folded(session, _just_under(session.conversation))
    assert len(_folds(session)) == 1
    assert _every_result_has_its_call(session.conversation)


async def test_the_persons_mid_turn_words_stay_and_a_done_check_folds(tmp_path: Path) -> None:
    messages = _turn(30)
    steer = ChatMessage(role="user", content="Also make the header centred.", steer=True)
    check = ChatMessage(role="user", content="Done-check failed: tests", steer=True, check=True)
    messages.insert(10, steer)
    messages.insert(20, check)
    session = _session(tmp_path, messages)
    turns_before = window_user_turns(session.conversation)
    await _announced_then_folded(session, _just_under(session.conversation))

    messages = session.conversation
    assert messages[3].content == _REQUEST
    assert messages[4] is steer
    assert is_fold(messages[5])
    assert check not in messages
    # The person's messages keep their numbers: history and edits count them.
    assert len(window_user_turns(messages)) == len(turns_before)


async def test_folded_images_go_and_the_kept_ones_stay(tmp_path: Path) -> None:
    messages = _turn(0)
    for index in range(30):
        messages += _step(index, image=True)
        messages += _step(100 + index, chars=3_000)
    session = _session(tmp_path, messages)
    before = count_images(session.conversation)
    await _announced_then_folded(session, _just_under(session.conversation))
    after = count_images(session.conversation)
    kept_images = sum(
        1 for m in session.conversation[5:] if m.role == "tool" and isinstance(m.content, list)
    )
    assert 0 < after < before
    assert after == kept_images


async def test_a_second_fold_replaces_the_first_note(tmp_path: Path) -> None:
    session = _session(tmp_path, _turn(30))
    point = _just_under(session.conversation)
    await _announced_then_folded(session, point)
    first = str(session.conversation[4].content)
    for index in range(30, 50):
        session.conversation.extend(_step(index))
    await _announced_then_folded(session, point)

    notes = [m for m in session.conversation if is_fold(m)]
    assert len(notes) == 1
    assert len(_folds(session)) == 2
    second = str(notes[0].content)
    assert second != first
    assert "part0.html" in second  # from the first fold
    assert "part37.html" in second  # from the second


async def test_too_few_older_steps_do_not_fold(tmp_path: Path) -> None:
    session = _session(tmp_path, _turn(FOLD_MIN_STEPS + 1, chars=60_000))
    await _announced_then_folded(session, 10_000)
    assert _folds(session) == []
    assert not any(is_fold(m) for m in session.conversation)


async def test_folding_off_never_folds(tmp_path: Path) -> None:
    session = _session(tmp_path, _turn(60))
    before = list(session.conversation)
    await _announced_then_folded(session, 0)
    assert session.conversation == before


async def test_a_small_window_folds_well_before_its_trim(tmp_path: Path) -> None:
    small = _tier(context_window=65_536, max_output_tokens=16_384)
    session = _session(tmp_path, _turn(30))
    assert _tokens(session.conversation) < budget_threshold(small)
    await _fold(session, 200_000, small)
    await _fold(session, 200_000, small)
    assert len(_folds(session)) == 1


def test_plan_keeps_the_latest_steps_within_half_the_point() -> None:
    messages = _turn(40)
    point = _just_under(messages)
    plan = plan_fold(messages, point, _COUNTER)
    assert plan is not None
    assert messages[plan.cut].role == "assistant"
    assert sum(1 for m in messages[plan.cut :] if m.role == "assistant") <= FOLD_KEEP_STEPS
    assert _tokens(messages[plan.cut :]) <= point * 0.5


# ── The rest of the app still reads the chat ─────────────────────────────


async def test_a_branch_past_a_fold_keeps_the_current_list(tmp_path: Path) -> None:
    messages = _turn(0)
    messages.append(
        ChatMessage(
            role="assistant",
            content=None,
            tool_calls=[
                ProviderToolCall(
                    id="t1",
                    type="function",
                    function=FunctionCall(
                        name="task_list",
                        arguments=json.dumps({"tasks": [{"content": "Old", "status": "done"}]}),
                    ),
                )
            ],
        )
    )
    saved = "Task list saved: all 1 done."
    messages.append(ChatMessage(role="tool", content=saved, tool_call_id="t1"))
    for index in range(30):
        messages += _step(index)
    session = _session(tmp_path, messages)
    current = [TaskListItem(content="Current", status="in_progress")]
    session.task_list = current
    await _announced_then_folded(session, _just_under(session.conversation))
    assert not any(
        call.function is not None and call.function.name == "task_list"
        for m in session.conversation
        for call in m.tool_calls or []
    )
    assert branch_task_list(session.conversation, current) == current


async def test_the_note_is_no_summary_and_history_does_not_show_it(tmp_path: Path) -> None:
    session = _session(tmp_path, _turn(30))
    await _announced_then_folded(session, _just_under(session.conversation))
    messages = session.conversation
    assert not any(is_summary(m) for m in messages)
    owners = [i for i in window_user_turns(messages) if i is not None]
    rows, _ = newest_rows(messages, owners, 0)
    assert all(FOLD_HEADER not in row.text for row in rows)
    assert [row.text for row in rows if row.role == "user"] == ["An earlier question", _REQUEST]


async def test_the_note_survives_a_save_and_load(tmp_path: Path) -> None:
    session = _session(tmp_path, _turn(30))
    await _announced_then_folded(session, _just_under(session.conversation))
    loaded = [chat_message_from_dict(chat_message_to_dict(m)) for m in session.conversation]
    assert [m.role for m in loaded] == [m.role for m in session.conversation]
    assert is_fold(loaded[4])


def test_the_summary_says_when_there_is_no_list(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    assert "no task list" in fold_summary(session)
    session.task_list = [TaskListItem(content="Fix the roof", status="pending")]
    assert "Fix the roof" in fold_summary(session)


# ── Through the loop ─────────────────────────────────────────────────────


class _Recording(MockProvider):
    """Notes the estimated size of each request when it was sent."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.sent_tokens: list[int] = []

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        self.sent_tokens.append(_tokens(list(request.messages)))
        async for item in super().chat_completion_stream(request):
            yield item


async def test_a_long_turn_folds_through_the_loop(tmp_path: Path) -> None:
    for index in range(40):
        (tmp_path / f"part{index}.html").write_text("<p>" + "z" * 12_000 + "</p>\n")
    reads = [
        Script(
            kind="tool_call",
            tool_name="fs_read",
            tool_arguments=json.dumps({"path": f"part{index}.html"}),
            narration=f"Checking part {index}.",
            prompt_tokens=0,  # no usage: the counter keeps its own ratio
        )
        for index in range(40)
    ]
    mock = _Recording(
        sequences={
            "fold-model": [*reads, Script(kind="stream", content="All done.", prompt_tokens=0)]
        }
    )
    config = ModelConfig(
        presets={"test": Preset(brain=_tier(), worker=_tier(), validator=_tier())},
        active_preset="test",
        compaction=CompactionConfig(summary="extractive", fold_at_tokens=40_000),
    )
    session = Session(str(tmp_path))
    dispatcher = make_dispatcher(tmp_path)
    runner = SessionRunner(
        session,
        loop_factory=lambda s: agent_loop(
            s,
            TierRouter(lead_turns=8),
            mock_factory(mock),
            config,
            tool_registry=dispatcher.registry,
            tool_dispatcher=dispatcher,
        ),
    )
    await runner.start()
    try:
        await session.add_user_message(_REQUEST)
        done = await wait_for_turn(session, 1, 60.0)
    finally:
        await runner.cancel()

    assert done.failed is False
    folds = _folds(session)
    assert folds, "a 40-step turn past 40k tokens folds"
    assert all(row.tokens_after < row.tokens_before for row in folds)
    assert any(is_fold(m) for m in session.conversation)
    assert _every_result_has_its_call(session.conversation)
    # Once folded, no request comes near the size the turn would have reached.
    assert max(mock.sent_tokens) < 60_000
