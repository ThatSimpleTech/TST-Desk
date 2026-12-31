"""A turn in a nearly full window reads each result once, not again and again (TD-5576).

The text around the turn (the system prompt, the tools, the summary of a
long chat, the todo list) can take most of a small window. The trim then
cut the newest result first, before the model had read it, and the fold
kept as many old stubs as the room held. The model fetched the result
again, it was cut again, and the turn never ended. Every loop test uses
MockProvider.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

from tests.test_loop import mock_factory
from tests.test_shell_tools import make_shell_dispatcher
from tstd.compaction import budget_threshold, estimate_tokens
from tstd.config import CompactionConfig, ModelConfig, Preset, TierConfig
from tstd.context.tokens import HeuristicTokenCounter
from tstd.context_fit import (
    RESULT_CHAR_FLOOR,
    fit_inflight_turn,
    unread_limit,
)
from tstd.loop import agent_loop
from tstd.mock import MockProvider, Script
from tstd.protocol import ContextCompacted, TaskListItem, TurnComplete
from tstd.provider import (
    ChatMessage,
    FunctionCall,
    ToolCall,
    content_as_text,
    tool_definition_payload,
)
from tstd.router import TierRouter
from tstd.session import Session, SessionRunner
from tstd.todo_loop import pinned_tokens, request_messages
from tstd.turn_fold import FOLD_KEEP_SHARE, fold_point, plan_fold, steps_room

_COUNTER = HeuristicTokenCounter()
_CUT = "chars elided"


def _tier(context_window: int = 32_768, max_output_tokens: int = 8_192) -> TierConfig:
    return TierConfig(
        slug="small-window",
        base_url="http://mock.local/v1",
        input_price=0.0,
        output_price=0.0,
        cache_read_price=0.0,
        context_window=context_window,
        max_output_tokens=max_output_tokens,
    )


def _step(call_id: str, *results: str) -> list[ChatMessage]:
    """One step: a reply with a call per result, then the results."""
    ids = [f"{call_id}-{n}" for n in range(len(results))]
    calls = [
        ToolCall(id=i, type="function", function=FunctionCall(name="fs_read", arguments="{}"))
        for i in ids
    ]
    return [
        ChatMessage(role="assistant", content=None, tool_calls=calls),
        *(
            ChatMessage(role="tool", content=text, tool_call_id=i)
            for i, text in zip(ids, results, strict=True)
        ),
    ]


def _turn(fixed_tokens: int, *steps: list[ChatMessage]) -> list[ChatMessage]:
    """A turn of *steps* after *fixed_tokens* of text that nothing can cut."""
    return [
        ChatMessage(role="system", content="s" * (fixed_tokens * 4)),
        ChatMessage(role="user", content="What did the repairs cost?"),
        *(message for step in steps for message in step),
    ]


def _results(messages: list[ChatMessage]) -> list[str]:
    return [content_as_text(m.content) for m in messages if m.role == "tool"]


def _tokens(messages: list[ChatMessage]) -> int:
    return estimate_tokens(messages, _COUNTER)[0]


# ── The trim ────────────────────────────────────────────────────────────


def test_a_result_the_model_has_not_read_is_cut_last() -> None:
    """The new result is the largest, and used to be the first to go."""
    tier = _tier()
    new = "n" * 6_000
    messages = _turn(
        15_000, _step("a", "a" * 5_000), _step("b", "b" * 5_000), _step("c", "c" * 5_000)
    ) + _step("d", new)
    assert _tokens(messages) > budget_threshold(tier)

    fitted, stats = fit_inflight_turn(messages, tier, _COUNTER)

    assert stats is not None
    assert _results(fitted)[-1] == new
    assert any(_CUT in text for text in _results(fitted)[:-1])
    assert _tokens(fitted) <= budget_threshold(tier)


def test_an_unread_result_may_use_the_margin_above_the_budget() -> None:
    """No room under the budget, but room in the window: the model reads it whole."""
    tier = _tier()
    new = "n" * RESULT_CHAR_FLOOR
    messages = _turn(19_000, _step("a", "a" * 900), _step("b", new))

    fitted, _stats = fit_inflight_turn(messages, tier, _COUNTER)

    assert _results(fitted)[-1] == new
    assert budget_threshold(tier) < _tokens(fitted) <= unread_limit(tier)


def test_the_request_stays_in_the_window_with_the_list_pinned() -> None:
    """Results the window cannot hold are cut, and the todo list counts too."""
    tier = _tier()
    messages = _turn(19_000, _step("a", *("n" * RESULT_CHAR_FLOOR for _ in range(4))))
    alone, _ = fit_inflight_turn(messages, tier, _COUNTER)
    listed, _ = fit_inflight_turn(messages, tier, _COUNTER, pinned_tokens=1_500)

    assert _tokens(alone) <= unread_limit(tier)
    assert _tokens(listed) + 1_500 <= unread_limit(tier)
    assert unread_limit(tier) < tier.context_window - tier.max_output_tokens


def test_a_read_result_does_not_use_the_margin() -> None:
    """One call later the same result is an older one, and the budget holds again."""
    tier = _tier()
    messages = _turn(18_000, _step("a", "a" * 900), _step("b", "n" * 8_000), _step("c", "ok"))
    fitted, _stats = fit_inflight_turn(messages, tier, _COUNTER)
    assert _tokens(fitted) <= budget_threshold(tier)
    assert _CUT in _results(fitted)[1]


def test_after_a_refusal_nothing_is_spared() -> None:
    """The retry's own budget holds for unread results as it did."""
    tier = _tier()
    half = budget_threshold(tier) // 2
    messages = _turn(4_000, _step("a", *("n" * 12_000 for _ in range(4))))
    fitted, _stats = fit_inflight_turn(messages, tier, _COUNTER, budget=half)
    assert _tokens(fitted) <= half


# ── The fold ────────────────────────────────────────────────────────────


def test_a_fold_leaves_room_for_the_next_result() -> None:
    """Shares of the fold point would keep as many stubs as the room holds."""
    tier = _tier()
    point = fold_point(200_000, tier)
    assert point is not None
    messages = _turn(15_000, *(_step(f"s{n}", "x" * 1_000) for n in range(15)))
    room = steps_room(messages, _tokens(messages), tier, _COUNTER)
    assert room is not None and room < point * FOLD_KEEP_SHARE

    assert plan_fold(messages, point, _COUNTER) is None  # as it was: no fold, a full window
    plan = plan_fold(messages, point, _COUNTER, room)
    assert plan is not None
    assert _tokens(messages[plan.cut :]) <= room * FOLD_KEEP_SHARE


def test_with_room_for_the_steps_the_fold_is_as_before() -> None:
    tier = _tier(262_144, 16_384)
    point = fold_point(200_000, tier)
    assert point is not None
    messages = _turn(12_000, *(_step(f"s{n}", "x" * 20_000) for n in range(30)))
    room = steps_room(messages, _tokens(messages), tier, _COUNTER)
    assert room is not None and room > point
    plan = plan_fold(messages, point, _COUNTER)
    assert plan is not None
    assert plan_fold(messages, point, _COUNTER, room) == plan


def test_the_pinned_list_takes_its_share_of_the_room(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    messages = _turn(1_000, _step("a", "text"))
    assert pinned_tokens(session, messages, _COUNTER) == 0
    session.task_list = [TaskListItem(content="Read the letters. " * 9, status="pending")]
    added = pinned_tokens(session, messages, _COUNTER)
    assert added == _tokens(request_messages(session, messages)) - _tokens(messages) > 0
    without = steps_room(messages, _tokens(messages), _tier(), _COUNTER)
    assert without is not None
    assert steps_room(messages, _tokens(messages) + added, _tier(), _COUNTER) == without - added


def test_a_rest_larger_than_the_window_folds_as_before() -> None:
    """No fold makes room there, so none is made for a few small steps."""
    tier = _tier()
    messages = _turn(26_000, *(_step(f"s{n}", "x" * 200) for n in range(12)))
    assert steps_room(messages, _tokens(messages), tier, _COUNTER) is None


# ── The whole turn ──────────────────────────────────────────────────────

_LETTERS = 14
#: Calls after which the stand-in stops. A turn needs less than half of them.
_GIVES_UP = 90
_SUM = re.compile(r"The roof came to (\d+) euros")
_READ = re.compile(r"Read whole: ([\d ]*)")


class _Reader(MockProvider):
    """Reads letters until it finds a sum, and knows only what the request shows.

    A letter counts as read when it stands there whole, or when the model's
    own list says so. It writes its list when the app asks for it.
    """

    def __init__(self) -> None:
        super().__init__()
        #: Each letter's result as the first request that held it showed it.
        self.shown: dict[str, str] = {}

    def _script_for(self, model: str) -> Script:
        request = self.calls[-1]
        texts = [content_as_text(m.content) for m in request.messages]
        letters: dict[str, str] = {}
        newest: list[str] = []
        for message, text in zip(request.messages, texts, strict=True):
            if message.role == "assistant":
                newest = []
                for call in message.tool_calls or ():
                    assert call.function is not None
                    path = json.loads(call.function.arguments).get("path")
                    if path:
                        letters[call.id] = path[:2]
            elif message.role == "tool" and message.tool_call_id in letters:
                newest.append(text)
                self.shown.setdefault(message.tool_call_id, text)
        read = {n for text in texts for found in _READ.findall(text) for n in found.split()}
        for message, text in zip(request.messages, texts, strict=True):
            if message.role == "tool" and message.tool_call_id in letters and _CUT not in text:
                read.add(letters[message.tool_call_id])

        found = next((euros for text in texts for euros in _SUM.findall(text)), None)
        only_list = [t.function.name for t in request.tools or () if t.function] == ["task_list"]
        if len(self.calls) > _GIVES_UP:
            script = Script(kind="text", content="I gave up.\n\nGoal: met")
        elif found is not None:
            answer = f"The roof came to {found} euros."
            if re.search(r"\[(?:pending|in progress)\]", texts[-1]):
                script = _list(answer, read, "done")
            else:
                look = f"{answer} Look {len(self.calls)}.\n\nGoal: met"
                script = Script(kind="text", content=look)
        elif only_list or any("task_list" in text for text in newest):
            script = _list("No sum yet.", read, "in_progress")
        else:
            left = [n for n in range(_LETTERS) if f"{n:02d}" not in read]
            script = Script(
                kind="tool_call",
                tool_name="fs_read",
                tool_arguments=json.dumps({"path": f"{left[0] if left else 0:02d}.txt"}),
            )
        tools = sum(len(json.dumps(tool_definition_payload(t))) for t in request.tools or ())
        script.prompt_tokens = (sum(map(len, texts)) + tools) * 2 // 7
        script.cached_tokens = None
        return script


def _list(found: str, read: set[str], status: str) -> Script:
    goal = {
        "request": "Say what the roof cost.",
        "quality": "The exact sum.",
        "check": "Read it in a letter.",
    }
    item = {
        "content": "Look through the letters",
        "status": status,
        "check": "The sum stands in a letter",
        "note": f"{found} Read whole: {' '.join(sorted(read))}",
    }
    return Script(
        kind="tool_call",
        tool_name="task_list",
        tool_arguments=json.dumps({"goal": goal, "tasks": [item]}),
    )


async def _ask(
    tmp_path: Path, summary_chars: int, tier: TierConfig | None = None
) -> tuple[_Reader, Session]:
    """A question in a chat whose summary takes *summary_chars* of the window."""
    for n in range(_LETTERS):
        lines = [f"Letter {n:02d}, part {part}: ".ljust(1_250, "~") for part in range(3)]
        if n == _LETTERS - 2:
            lines[1] = "The roof came to 481 euros".rjust(640, "~").ljust(1_250, "~")
        (tmp_path / f"{n:02d}.txt").write_text("\n".join(lines))
    tier = tier or _tier()
    config = ModelConfig(
        presets={"t": Preset(brain=tier, worker=tier, validator=tier)},
        active_preset="t",
        compaction=CompactionConfig(summary="extractive"),
    )
    session = Session(str(tmp_path))
    session.conversation[:] = [
        ChatMessage(role="system", content="s"),
        ChatMessage(
            role="system",
            content="[Earlier conversation compacted] (14 user turns)\n" + "k" * summary_chars,
        ),
    ]
    reader = _Reader()
    dispatcher = make_shell_dispatcher(tmp_path)
    runner = SessionRunner(
        session,
        loop_factory=lambda s: agent_loop(
            s,
            TierRouter(lead_turns=500),
            mock_factory(reader),
            config,
            tool_registry=dispatcher.registry,
            tool_dispatcher=dispatcher,
        ),
    )
    await runner.start()
    await session.add_user_message("What did the roof cost? The letters say it.")
    for _ in range(3_000):
        # A model that keeps making one and the same call is paused, not ended.
        events = session.event_log.all_events
        if session.state == "paused" or any(isinstance(e, TurnComplete) for e in events):
            break
        await asyncio.sleep(0.02)
    await runner.cancel()
    return reader, session


def _cuts(session: Session, trigger: str) -> int:
    return sum(
        isinstance(e, ContextCompacted) and e.trigger == trigger
        for e in session.event_log.all_events
    )


async def test_a_turn_in_a_nearly_full_window_ends(tmp_path: Path) -> None:
    """Three quarters of the budget are taken before the turn's first step."""
    reader, session = await _ask(tmp_path, 27_000)
    replies = "".join(
        content_as_text(m.content) for m in session.conversation if m.role == "assistant"
    )
    assert "The roof came to 481 euros" in replies
    assert len(reader.calls) < _GIVES_UP // 2
    assert _cuts(session, "inflight_trim") > 0
    # Each letter was read as the tool gave it, so none was fetched twice for that.
    assert not [text for text in reader.shown.values() if _CUT in text]


async def test_a_turn_that_is_never_trimmed_is_not_measured_by_its_room(tmp_path: Path) -> None:
    reader, session = await _ask(tmp_path, 2_000, _tier(49_152))
    assert len(reader.calls) < _GIVES_UP // 2
    assert _cuts(session, "fold") > 0
    assert _cuts(session, "inflight_trim") == 0
    assert session.turn_fold.trimmed is False
