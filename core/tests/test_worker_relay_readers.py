"""Readers of the parent's log that a child's relayed calls must not move (TD-5423).

A child's tool calls are relayed onto its parent's event log, but they are
no message of the parent's conversation and no refusal of the parent's
turn: the history before a window, ``tst run``'s refusals, a scheduled run's
parked receipt and the mail's reply read past them.
"""

from __future__ import annotations

from tests.test_chat_history import SID, _delta, _done, _garden, _history, _texts, _turn
from tstd.cli_turn import _TurnReader
from tstd.protocol import AssistantDelta, DaemonEvent, ToolCall, ToolResult
from tstd.scheduler.email_delivery import final_assistant_text
from tstd.scheduler.park import parked_outcome
from tstd.session import Session


def _relayed(parent_call: str) -> list[DaemonEvent]:
    tag = {"worker_id": "run-1", "parent_call_id": parent_call}
    call_id = f"{parent_call}/call_0"
    return [
        ToolCall(session_id=SID, tool_call_id=call_id, name="fs_read", arguments={}, seq=1, **tag),
        ToolResult(
            session_id=SID, tool_call_id=call_id, status="success", output="x", seq=1, **tag
        ),
    ]


def test_the_history_before_a_window_reads_past_a_childs_calls() -> None:
    own = [
        ToolResult(session_id=SID, tool_call_id="c2", status="success", output="x", seq=1),
        _delta("Tomatoes and basil."),
        _done(),
        _turn("When to water?", 2),
    ]
    plain = _history(_garden(), own)
    with_child = _history(_garden(), [*_relayed("c2"), *own])
    assert _texts(with_child) == _texts(plain)
    assert _texts(with_child)[-1] == "assistant: Checking."
    assert with_child.user_turns == plain.user_turns == 2


async def test_tst_run_does_not_count_a_childs_refusal_as_the_turns() -> None:
    reader = _TurnReader(session_id="s", output="text", ours=True, content=None)
    tag = {"worker_id": "run-1", "parent_call_id": "c1"}
    call = {"type": "tool_call", "session_id": "s", "tool_call_id": "c1/x", "name": "fs_write"}
    refused = {
        "type": "tool_result",
        "session_id": "s",
        "tool_call_id": "c1/x",
        "status": "error",
        "error_code": "approval_denied",
    }
    done = {"type": "turn_complete", "session_id": "s", "failed": False}
    for event in ({**call, **tag}, {**refused, **tag}):
        assert await reader.feed(None, event) is None
    outcome = await reader.feed(None, done)
    assert outcome is not None and outcome.status != "refused"
    assert reader.refusals == []


def test_the_mails_reply_is_after_the_last_call_of_the_sessions_own() -> None:
    events = [
        AssistantDelta(session_id="s", seq=1, delta="delegating"),
        ToolCall(session_id="s", seq=2, tool_call_id="d", name="delegate", arguments={}),
        AssistantDelta(session_id="s", seq=3, delta="FINAL-REPORT"),
        # A background worker's call relayed after the reply (TD-5423).
        ToolCall(
            session_id="s",
            seq=4,
            tool_call_id="d/c0",
            name="fs_read",
            arguments={},
            worker_id="run-1",
            parent_call_id="d",
        ),
    ]
    assert final_assistant_text(events) == "FINAL-REPORT"


async def test_a_parked_runs_receipt_is_not_a_childs_denial() -> None:
    session = Session("/tmp/ws")
    await session.event_log.add(
        ToolResult(
            session_id=session.id,
            tool_call_id="d/c0",
            status="error",
            output="Denied: a worker's write",
            error_code="approval_denied",
            worker_id="run-1",
            parent_call_id="d",
            seq=1,
        )
    )
    _outcome, text = parked_outcome(session)
    assert "a worker's write" not in text
