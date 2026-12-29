"""TD-5574: the model's messages of a chat, made again from the chat's log."""

from __future__ import annotations

import json
from typing import Any

from tests.test_attach_history import SID
from tests.test_chat_files_lost import _brief, _end, _numbered, _says, _user
from tstd.chat_history import restorable_history
from tstd.conversation_rebuild import NO_RESULT, rebuilt_conversation
from tstd.earlier_messages import add_events
from tstd.protocol import (
    AssistantRetract,
    ConversationReset,
    SteerPoint,
    ToolCall,
    ToolResult,
)


def _call(call: str, **fields: Any) -> ToolCall:
    arguments = {"path": f"{call}.md"}
    return ToolCall(
        session_id=SID, tool_call_id=call, name="fs_read", arguments=arguments, seq=1, **fields
    )


def _result(call: str, text: str, **fields: Any) -> ToolResult:
    return ToolResult(
        session_id=SID, tool_call_id=call, status="success", output=text, seq=1, **fields
    )


def test_the_log_makes_messages_a_provider_takes() -> None:
    events = _numbered(
        _user("read both"),
        _says("I ", "a"),
        _says("look.", "a"),
        _call("c1"),
        _call("c2"),
        _result("c2", "two"),
        _result("c1", "one"),
        _call("c3"),
        _call("helper", worker_id="w"),
        _result("helper", "not the chat's", worker_id="w"),
        _user("and be quick", steer=SteerPoint(turn_id="read both", step=2)),
        _says("bro", "b"),
        AssistantRetract(session_id=SID, response_id="b", reason="cut_off", seq=1),
        _says("Done.", "c"),
        _end(),
        _user("thanks"),
    )
    messages = rebuilt_conversation(events, None)
    assert _brief(messages) == [
        ("user", "read both"),
        ("assistant", "I look.", ["c1", "c2"]),
        ("tool", "one"),
        ("tool", "two"),
        ("assistant", None, ["c3"]),
        ("tool", NO_RESULT),
        ("user", "and be quick"),
        ("assistant", "Done."),
        ("user", "thanks"),
    ]
    assert [m.steer for m in messages if m.role == "user"] == [False, True, False]
    calls = messages[1].tool_calls
    assert (
        calls and calls[0].function and json.loads(calls[0].function.arguments) == {"path": "c1.md"}
    )


def test_only_the_branch_the_chat_is_on_and_what_was_said_before_the_log() -> None:
    before = _numbered(_user("first"), _says("one"), _end(), _user("second"), _says("two"), _end())
    earlier = add_events(None, before)
    edit = ConversationReset(
        session_id=SID, user_index=1, sibling_index=1, sibling_count=2, content="2nd", seq=1
    )
    log = _numbered(_user("third"), _says("three"), _end(), edit, _user("2nd"), first=7)
    assert _brief(rebuilt_conversation(log, earlier)) == [
        ("user", "first"),
        ("assistant", "one"),
        ("user", "2nd"),
    ]
    assert _brief(rebuilt_conversation(log[:3], earlier))[-2:] == [
        ("user", "third"),
        ("assistant", "three"),
    ]
    # Numbered as the window numbers them, so an edit still finds its message.
    history = restorable_history(SID, rebuilt_conversation(log[:3], earlier), log[:3])
    assert history.user_turns == 2
    assert rebuilt_conversation(_numbered(_says("nobody asked")), None) == []
