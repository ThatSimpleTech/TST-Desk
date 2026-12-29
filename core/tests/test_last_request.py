"""Why a provider read the chat again at full price (TD-5588)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import make_shell_dispatcher
from tstd.compaction_text import _SUMMARY_HEADER, FOLD_HEADER
from tstd.cost import CostTracker
from tstd.last_request import PAUSE_SECONDS, WORTH_TELLING, FullReads
from tstd.mock import MockProvider, Script
from tstd.protocol import ContextUsage, CostUpdate, DaemonEvent, FullRead
from tstd.provider import (
    TOOL_IMAGE_MOVED,
    ChatMessage,
    FunctionCall,
    FunctionDefinition,
    ToolCall,
    ToolDefinition,
    Usage,
)
from tstd.router import TierRouter
from tstd.session import Session

SERVER, MODEL = "https://one.example/v1", "maker/one"
#: Half a dollar for a million tokens more than from memory.
PRICE = 0.5 / 1_000_000


def _tool(name: str) -> ToolDefinition:
    return ToolDefinition(function=FunctionDefinition(name=name, description="Does it."))


def _user(text: str) -> ChatMessage:
    return ChatMessage(role="user", content=text)


def _step(n: int, result: str) -> list[ChatMessage]:
    call = ToolCall(id=f"c{n}", function=FunctionCall(name="shell", arguments="{}"))
    return [
        ChatMessage(role="assistant", content=f"Step {n}.", tool_calls=[call]),
        ChatMessage(role="tool", content=result, tool_call_id=f"c{n}"),
    ]


def _picture(data: str) -> ChatMessage:
    image = {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}}
    return ChatMessage(role="user", content=[{"type": "text", "text": "Look."}, image])


SYSTEM = ChatMessage(role="system", content="You are an agent. " * 200)
TOOLS = (_tool("fs_read"), _tool("shell"))
#: Some 200,000 characters. The provider counts them as 50,000 tokens.
CHAT = [
    SYSTEM,
    _user("Build it."),
    *_step(1, "a" * 40_000),
    _picture("one"),
    *[m for n in range(2, 6) for m in _step(n, str(n) * 38_000)],
]
#: The list that is kept in view goes at the end of each request, and always differs.
LIST = _user("[Todo list] 1 of 4 done")
SIZE = 50_000


def _call(
    reads: FullReads,
    messages: Sequence[ChatMessage],
    remembered: int | None,
    *,
    at: float = 0.0,
    size: int = SIZE,
    model: str = MODEL,
    server: str = SERVER,
    tools: Sequence[ToolDefinition] | None = TOOLS,
    level: dict[str, Any] | None = None,
) -> None:
    """A call asked at *at* that took ten seconds."""
    usage = Usage(prompt_tokens=size, cached_prompt_tokens=remembered)
    reads.note(server, model, messages, tools, level, usage, asked=at, ended=at + 10, price=PRICE)


def _why(
    after: Sequence[ChatMessage], remembered: int | None = 1_000, **more: Any
) -> list[tuple[str, int]]:
    reads = FullReads()
    _call(reads, [*CHAT, LIST], 0)
    assert reads.lines() == []  # the first request is new, not read again
    _call(reads, [*after, _user("[Todo list] 2 of 4 done")], remembered, **{"at": 20.0, **more})
    return [(line.reason, line.times) for line in reads.lines()]


def _with(at: int, message: ChatMessage) -> list[ChatMessage]:
    return [*CHAT[:at], message, *CHAT[at + 1 :], *_step(6, "done")]


MORE = [*CHAT, *_step(6, "done")]
SHRUNK = _step(1, f"[Image shrunk]\n{TOOL_IMAGE_MOVED}")[1]


def _system(added: str) -> list[ChatMessage]:
    return [SYSTEM, ChatMessage(role="system", content=added), *CHAT[1:]]


@pytest.mark.parametrize(
    ("why", "messages", "more"),
    [
        ("model", MORE, {"model": "maker/two"}),
        ("model", MORE, {"server": "https://two.example/v1"}),
        ("level", MORE, {"level": {"reasoning_effort": "high"}}),
        ("tools", MORE, {"tools": [*TOOLS, _tool("send_file")]}),
        ("tools", MORE, {"tools": None}),
        ("instructions", _with(0, ChatMessage(role="system", content="Another one.")), {}),
        ("instructions", _system("A rule that was found."), {}),
        ("summary", [*_system(f"{_SUMMARY_HEADER}\nWhat was said."), *CHAT[3:]], {}),
        ("summary", [*_system(f"{FOLD_HEADER} (4 steps)"), *CHAT[3:]], {}),
        ("picture", _with(4, _picture("smaller")), {"remembered": 11_000}),
        ("picture", _with(3, SHRUNK), {}),
        ("result", _with(3, _step(1, "[cleared]")[1]), {}),
        ("message", _with(1, _user("Build it, please.")), {}),
        ("pause", MORE, {"at": 10.0 + PAUSE_SECONDS + 1}),
        ("forgotten", MORE, {"at": 10.0 + PAUSE_SECONDS}),
    ],
)
def test_the_reason(why: str, messages: list[ChatMessage], more: dict[str, Any]) -> None:
    assert _why(messages, **more) == [(why, 1)]


@pytest.mark.parametrize(
    ("messages", "more"),
    [
        # Only the list at the end, which always differs, was read again.
        (MORE, {"remembered": 49_000}),
        (MORE, {"remembered": SIZE - WORTH_TELLING + 1}),
        # A provider that says nothing of its memory.
        (MORE, {"remembered": None}),
        (MORE, {"remembered": None, "at": 9_999.0}),
        (_with(1, _user("Build it, please.")), {"remembered": None}),
        # Another model that somebody else's request had warmed up.
        (MORE, {"remembered": 48_000, "model": "maker/two"}),
    ],
)
def test_no_line(messages: list[ChatMessage], more: dict[str, Any]) -> None:
    assert _why(messages, **more) == []


def test_new_text_is_not_read_again() -> None:
    """A long result that comes with a change is paid for once, like any new text."""
    reads = FullReads()
    _call(reads, [*CHAT, LIST], 0)
    _call(reads, [*CHAT, *_step(6, "x" * 200_000), LIST], 49_000, at=20.0, size=100_000)
    assert reads.lines() == []
    _call(reads, [*CHAT, *_step(6, "x" * 200_000), LIST], 0, at=40.0, size=100_000)
    assert [(line.reason, line.tokens) for line in reads.lines()] == [("forgotten", 100_000)]


def test_what_changed_in_its_place_had_been_sent() -> None:
    """One picture of many was made smaller: all of them, and what follows, are read again."""
    look = {"type": "text", "text": "x" * 30_000}
    before = ChatMessage(role="user", content=[*(_picture("one").content or []), look])
    after = ChatMessage(role="user", content=[*(_picture("two").content or []), look])
    reads = FullReads()
    _call(reads, [*CHAT[:4], before, CHAT[-1], LIST], 0, size=40_000)
    _call(reads, [*CHAT[:4], after, CHAT[-1], LIST, LIST], 20_000, at=20.0, size=40_000)
    (line,) = reads.lines()
    assert line.reason == "picture" and 19_000 < line.tokens <= 20_000


def test_a_change_after_the_place_where_the_memory_ended_is_not_the_reason() -> None:
    late = len(CHAT) - 1
    changed = [*CHAT[:late], _step(5, "[cleared]")[1], *_step(6, "done")]
    assert _why(changed, 41_000) == []  # only the last step was read again
    assert _why(changed, 1_000) == [("forgotten", 1)]
    assert _why(changed, 1_000, at=9_999.0) == [("pause", 1)]


def test_the_list_at_the_end_is_never_the_reason() -> None:
    """A provider that remembers in large blocks may miss the last ones."""
    assert _why(MORE, 38_000) == [("forgotten", 1)]


def test_the_reasons_add_up_the_dearest_first() -> None:
    reads = FullReads()
    _call(reads, CHAT, 0)
    _call(reads, CHAT, 20_000, at=1_000.0)
    _call(reads, CHAT, 10_000, at=2_000.0)
    _call(reads, CHAT, 0, at=2_020.0, tools=[*TOOLS, _tool("send_file")])
    pause, tools = reads.lines()
    assert (pause.reason, pause.times, pause.tokens) == ("pause", 2, 70_000)
    assert pause.extra_cost == pytest.approx(0.035)
    assert (tools.reason, tools.times) == ("tools", 1)
    assert tools.extra_cost < pause.extra_cost


def test_two_models_are_each_compared_with_their_own_last_request() -> None:
    reads = FullReads()
    _call(reads, CHAT, 0)
    _call(reads, CHAT, 0, at=20.0, model="maker/two")  # it had not read the chat yet
    _call(reads, MORE, 49_000, at=40.0)
    _call(reads, MORE, 49_000, at=60.0, model="maker/two")
    assert [(line.reason, line.times) for line in reads.lines()] == [("model", 1)]


def test_an_answer_that_was_cut_off_was_no_pause() -> None:
    reads = FullReads()
    _call(reads, CHAT, 0)
    reads.answering(SERVER, MODEL, 1_000.0)
    _call(reads, MORE, 0, at=1_020.0)
    assert [line.reason for line in reads.lines()] == ["forgotten"]


# ── Over a restart ──────────────────────────────────────────────────────


def _log() -> list[DaemonEvent]:
    line = FullRead(reason="pause", times=2, tokens=40_000, extra_cost=0.02)
    cost = CostUpdate(
        session_id="s",
        turn_cost=0,
        session_cost=1,
        total_cost=1,
        full_reads=[line],
        seq=2,
        ts=1_000.0,
    )
    usage = ContextUsage(
        session_id="s",
        tier="brain",
        model=MODEL,
        used_tokens=SIZE,
        context_window=200_000,
        compact_at=160_000,
        seq=1,
    )
    # The app sends the figures again when it starts, long after the last answer.
    return [usage, cost, cost.model_copy(update={"seq": 3, "ts": 9_000.0})]


def test_a_restart_goes_on_with_the_sums_and_knows_the_pause() -> None:
    reads = FullReads()
    reads.go_on_from(_log())
    _call(reads, CHAT, 0, at=9_100.0)
    (line,) = reads.lines()
    assert (line.reason, line.times, line.tokens) == ("pause", 3, 90_000)


def test_what_stood_in_a_request_before_the_restart_is_unknown() -> None:
    reads = FullReads()
    reads.go_on_from(_log())
    _call(reads, CHAT, 0, at=1_100.0)
    assert [(line.reason, line.times) for line in reads.lines()] == [("pause", 2)]


def test_another_model_after_the_restart_had_not_read_the_chat() -> None:
    reads = FullReads()
    reads.go_on_from(_log())
    _call(reads, CHAT, 0, at=1_100.0, model="maker/two")
    assert {line.reason for line in reads.lines()} == {"pause", "model"}


def test_a_log_from_before_has_nothing_to_go_on_from() -> None:
    reads = FullReads()
    reads.go_on_from([])
    _call(reads, CHAT, 0, at=9_100.0)
    assert reads.lines() == []


# ── What it cost ────────────────────────────────────────────────────────


def test_what_a_token_costs_more_when_it_is_read_again() -> None:
    config = make_config()
    tracker = CostTracker(config)
    usage = Usage(prompt_tokens=50_000, cached_prompt_tokens=10_000)
    tier = config.tier("brain").model_copy(update={"input_price": 3.0, "cache_read_price": 0.3})
    more = tracker.price_of_reading_again("brain", usage, tier)
    assert more == pytest.approx(2.7 / 1_000_000)
    free = tier.model_copy(update={"input_price": 0.0, "cache_read_price": 0.0})
    assert tracker.price_of_reading_again("brain", usage, free) == 0
    # A price nobody would charge: reading from memory is never made to look dearer.
    odd = tier.model_copy(update={"input_price": 0.1})
    assert tracker.price_of_reading_again("brain", usage, odd) == 0


# ── In a chat ───────────────────────────────────────────────────────────


async def test_a_chat_says_why_it_was_read_again(tmp_path: Path) -> None:
    """The first call is new. The second takes what it can from memory. The third has
    lost it, and nothing that the app sent had changed."""
    replies = [
        Script(kind="text", content=text, prompt_tokens=60_000, cached_tokens=remembered)
        for text, remembered in (("One.", 0), ("Two.", 59_000), ("Three.", 0), ("Four.", None))
    ]
    session = Session(str(tmp_path))
    dispatcher = make_shell_dispatcher(tmp_path)
    mock = MockProvider(sequences={"test-brain": replies})
    runner = await start_loop(
        session, TierRouter(lead_turns=80), mock, make_config(), dispatcher.registry, dispatcher
    )
    try:
        for turn in range(1, 5):
            await session.add_user_message(f"Question {turn}?")
            await wait_for_turn(session, turn, 10.0)
    finally:
        await runner.cancel()
    found = [
        [(line.reason, line.times) for line in event.full_reads]
        for event in session.event_log.all_events
        if isinstance(event, CostUpdate)
    ]
    assert found[0] == [] and found[-1] == [("forgotten", 1)]
    assert found.count([]) >= 2
