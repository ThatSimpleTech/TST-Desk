"""PERF2-08 / CHAT-03: a finished turn's streamed chunks are stored as one event per run."""

from __future__ import annotations

from pathlib import Path

import pytest

from tstd.protocol import AssistantDelta, AssistantReasoning, ToolCall, TurnComplete, UserTurn
from tstd.session import SessionEventLog
from tstd.session_persist import SessionPersist

SID = "s1"


def _done() -> TurnComplete:
    return TurnComplete(session_id=SID, tokens=1, cost=0.0, tier="brain", duration=0.1, seq=1)


async def _turn(log: SessionEventLog, words: int, *, tool_between: bool = False) -> None:
    await log.add(UserTurn(session_id=SID, turn_id="t", content="q", seq=1))
    await log.add(AssistantReasoning(session_id=SID, delta="think ", seq=1))
    await log.add(AssistantReasoning(session_id=SID, delta="more ", seq=1))
    for n in range(words):
        await log.add(AssistantDelta(session_id=SID, delta=f"w{n} ", response_id="r1", seq=1))
        if tool_between and n == words // 2:
            await log.add(
                ToolCall(
                    session_id=SID,
                    tool_call_id="c",
                    name="read",
                    arguments={},
                    decision_class="A",
                    seq=1,
                )
            )
    await log.add(_done())


@pytest.mark.asyncio
async def test_a_long_reply_is_one_event_once_the_turn_completes() -> None:
    log = SessionEventLog()
    await _turn(log, 5000)
    kinds = [type(e).__name__ for e in log.all_events]
    assert kinds == ["UserTurn", "AssistantReasoning", "AssistantDelta", "TurnComplete"]
    reply = log.all_events[2]
    assert isinstance(reply, AssistantDelta)
    assert reply.delta == "".join(f"w{n} " for n in range(5000))
    assert reply.response_id == "r1"
    reasoning = log.all_events[1]
    assert isinstance(reasoning, AssistantReasoning)
    assert reasoning.delta == "think more "


@pytest.mark.asyncio
async def test_a_tool_call_splits_the_reply_into_two_runs() -> None:
    log = SessionEventLog()
    await _turn(log, 10, tool_between=True)
    kinds = [type(e).__name__ for e in log.all_events]
    assert kinds.count("AssistantDelta") == 2
    assert kinds.index("ToolCall") == 3


@pytest.mark.asyncio
async def test_a_reattach_from_inside_a_run_gets_only_what_it_missed() -> None:
    log = SessionEventLog()
    await log.add(UserTurn(session_id=SID, turn_id="t", content="q", seq=1))
    seqs = []
    for word in ("alpha ", "beta ", "gamma "):
        added = await log.add(AssistantDelta(session_id=SID, delta=word, seq=1))
        seqs.append(added.seq)
    await log.add(_done())
    tail = log.events_from(seqs[1])
    first = tail[0]
    assert isinstance(first, AssistantDelta)
    assert first.delta == "beta gamma "
    assert isinstance(tail[-1], TurnComplete)
    # A full replay still gets the whole reply.
    whole = [e for e in log.events_from(1) if isinstance(e, AssistantDelta)]
    assert whole[0].delta == "alpha beta gamma "


@pytest.mark.asyncio
async def test_a_reply_still_streaming_is_not_merged() -> None:
    log = SessionEventLog()
    await log.add(UserTurn(session_id=SID, turn_id="t", content="q", seq=1))
    for n in range(5):
        await log.add(AssistantDelta(session_id=SID, delta=f"w{n}", seq=1))
    assert sum(isinstance(e, AssistantDelta) for e in log.all_events) == 5


def test_the_file_keeps_turns_not_tokens(tmp_path: Path) -> None:
    persist = SessionPersist(tmp_path, log_max_events=1000)
    seq = 0

    def add(event: object) -> None:
        nonlocal seq
        seq += 1
        persist.append_event(SID, event.model_copy(update={"seq": seq}))  # type: ignore[attr-defined]

    for turn in range(20):
        add(UserTurn(session_id=SID, turn_id=f"t{turn}", content=f"q{turn}", seq=1))
        for n in range(300):
            add(AssistantDelta(session_id=SID, delta=f"w{n} ", seq=1))
        add(_done())
        assert persist.coalesce_last_turn(SID) == 1
    lines = (persist.dir_for(SID) / "events.jsonl").read_text().splitlines()
    # 20 turns of 300 tokens would be 6,040 lines, trimmed to the 1,000
    # cap; merged it is 3 a turn and the first turn is still there.
    assert len(lines) == 60
    assert '"content":"q0"' in lines[0]
