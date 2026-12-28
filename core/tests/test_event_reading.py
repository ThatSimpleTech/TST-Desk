"""Reading a chat's log the quick way gives what the slow way gave (TD-5578)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from tstd.branch_log import _Branches, branch_events
from tstd.hooks import HOOK_BLOCKED_NOTE
from tstd.protocol import (
    AssistantDelta,
    ConversationReset,
    DaemonEvent,
    DaemonEventT,
    HandshakeError,
    ToolCall,
    ToolResult,
    TurnComplete,
    UserTurn,
    parse_daemon_event,
)

SAMPLES = json.loads(
    (Path(__file__).parents[2] / "ui/src/lib/protocol-fixtures.json").read_text(encoding="utf-8")
)
SID = "s1"
ANY_EVENT: TypeAdapter[DaemonEvent] = TypeAdapter(DaemonEventT)


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_every_event_is_read_the_same_from_text_and_from_values(name: str) -> None:
    sample = SAMPLES[name]
    try:
        slow = ANY_EVENT.validate_python(sample)
    except ValueError:
        with pytest.raises(HandshakeError):
            parse_daemon_event(json.dumps(sample))
        return
    last = {**{key: value for key, value in sample.items() if key != "type"}, "type": slow.type}
    for text in (
        slow.model_dump_json(),
        json.dumps(sample),
        json.dumps(sample, ensure_ascii=False, indent=1),
        json.dumps(last),
    ):
        assert parse_daemon_event(text) == slow


def test_what_only_the_slow_way_reads_is_still_read() -> None:
    half = '{"type":"assistant_delta","seq":1,"session_id":"s1","delta":"a\\ud83d"}'
    event = parse_daemon_event(half)
    assert isinstance(event, AssistantDelta)
    assert event.delta.startswith("a")
    deep = "[" * 300 + "]" * 300
    call = '{"type":"tool_call","seq":1,"session_id":"s1","tool_call_id":"c","name":"x",'
    call += f'"arguments":{{"a":{deep}}}}}'
    assert isinstance(parse_daemon_event(call), ToolCall)


@pytest.mark.parametrize(
    ("raw", "says"),
    [
        ("{oops", "Invalid JSON"),
        ("[]", "Event must be a JSON object"),
        ('{"seq":1}', "Event missing string 'type' field"),
        ('{"type":"glow","seq":1}', "glow"),
        ('{"type":"assistant_delta","seq":0,"session_id":"s1","delta":""}', "seq"),
    ],
)
def test_a_bad_event_is_refused_with_the_same_words(raw: str, says: str) -> None:
    with pytest.raises(HandshakeError, match=says):
        parse_daemon_event(raw)


def _said(seq: int, text: str) -> list[DaemonEvent]:
    return [
        UserTurn(session_id=SID, turn_id=f"t{seq}", content=text, seq=seq),
        AssistantDelta(session_id=SID, delta=f"About {text}", seq=seq + 1),
        TurnComplete(session_id=SID, tokens=1, cost=0.0, tier="brain", duration=1.0, seq=seq + 2),
    ]


@pytest.mark.parametrize("first", [1, 40])
def test_a_chat_with_one_branch_is_all_there(first: int) -> None:
    """A helper's calls and a message a hook held back are left out, nothing else."""
    of_helper = {"tool_call_id": "w1/1", "worker_id": "w1", "parent_call_id": "c0"}
    held: list[DaemonEvent] = [
        UserTurn(session_id=SID, turn_id="held", content="No", seq=first + 6),
        AssistantDelta(session_id=SID, delta=f"{HOOK_BLOCKED_NOTE}: no", seq=first + 7),
    ]
    helped: list[DaemonEvent] = [
        ToolCall(session_id=SID, name="x", arguments={}, seq=first + 8, **of_helper),
        ToolResult(session_id=SID, status="success", output="", seq=first + 9, **of_helper),
    ]
    own = [*_said(first, "one"), *_said(first + 3, "two")]
    last = _said(first + 10, "three")
    events = branch_events([*own, *held, *helped, *last])
    assert events == [*own, *last]
    # The long way, for a chat that has branches, says the same.
    branches = _Branches(whole=first == 1)
    for event in events:
        branches.add(event, starts=isinstance(event, UserTurn))
    assert events == [event for turn in (branches.first, *branches.turns) for event in turn]


def test_an_edited_message_still_leaves_its_old_branch() -> None:
    edit = ConversationReset(
        session_id=SID, user_index=1, content="other", sibling_index=1, sibling_count=2, seq=7
    )
    first, left, now = _said(1, "one"), _said(4, "two"), _said(8, "other")
    assert branch_events([*first, *left, edit, *now]) == [*first, *now]
