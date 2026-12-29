"""TD-5574: the model's messages of a chat, made again from the chat's log."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.test_attach_history import SID
from tests.test_chat_files_lost import _brief, _end, _numbered, _says, _user
from tstd.chat_history import restorable_history
from tstd.conversation_rebuild import NO_RESULT, rebuilt, rebuilt_conversation
from tstd.earlier_messages import add_events, with_earlier
from tstd.hooks import HOOK_BLOCKED_NOTE
from tstd.protocol import (
    AssistantRetract,
    ConversationReset,
    DaemonEvent,
    SteerPoint,
    ToolCall,
    ToolResult,
)
from tstd.provider import ChatMessage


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


def _edit(turn: int, text: str) -> ConversationReset:
    return ConversationReset(
        session_id=SID, user_index=turn, sibling_index=1, sibling_count=2, content=text, seq=1
    )


def _asked(messages: list[ChatMessage]) -> list[Any]:
    return [m.content for m in messages if m.role == "user"]


def _turns(first: int, count: int) -> list[DaemonEvent]:
    return [
        e for n in range(first, first + count) for e in (_user(f"q{n}"), _says(f"a{n}"), _end())
    ]


@pytest.mark.parametrize("edited", [2, 5])
def test_an_edit_leaves_the_turns_between_the_logs_beginning_and_itself(edited: int) -> None:
    """TD-5605: only the ones in ``earlier.json`` and the new one were left."""
    whole = _numbered(*_turns(0, 6), _edit(edited, "new"), _user("new"))
    left = [f"q{n}" for n in range(edited)]
    for cut in range(1, 18):
        made = rebuilt(whole[cut:], add_events(None, whole[:cut]))
        assert _asked(made.messages) == [*left, "new"], cut
        assert made.gaps is False


def test_the_two_writes_of_a_shortened_log_can_be_parted_by_a_stop() -> None:
    """The messages were kept and the log is still whole: its first turns are in both."""
    whole = _numbered(*_turns(0, 6), _edit(4, "new"), _user("new"))
    first, earlier = whole[3:], add_events(None, whole[:3])
    earlier = add_events(earlier, first[:6])  # the log was not shortened after this
    assert _asked(rebuilt(first, earlier).messages) == ["q0", "q1", "q2", "q3", "new"]


def test_what_cannot_be_numbered_is_told() -> None:
    """The beginning went in a version that kept no messages: nobody knows the numbers."""
    log = _numbered(*_turns(3, 3), _edit(5, "new"), _user("new"), first=400)
    made = rebuilt(log, None)
    assert _asked(made.messages) == ["new"] and made.gaps is True
    assert rebuilt(log[:9], None).gaps is False


@pytest.mark.parametrize("cut", range(1, 9))
def test_a_blocked_message_and_a_withdrawn_reply_stay_out_wherever_the_log_was_cut(
    cut: int,
) -> None:
    whole = _numbered(
        _user("ordinary"),
        _says("yes"),
        _end(),
        _user("secret"),
        _says(HOOK_BLOCKED_NOTE + "no"),
        _end(),
        _user("go"),
        _says("broken", "x"),
        AssistantRetract(session_id=SID, response_id="x", reason="cut_off", seq=1),
        _says("fine", "y"),
        _end(),
    )
    for again in (cut, min(cut + 1, 10)):  # cut once, and in the very next place once more
        earlier = add_events(add_events(None, whole[:cut]), whole[cut:again])
        assert _brief(rebuilt(whole[again:], earlier).messages) == [
            ("user", "ordinary"),
            ("assistant", "yes"),
            ("user", "go"),
            ("assistant", "fine"),
        ]
        history = with_earlier(restorable_history(SID, [], whole[again:]), earlier, whole[again:])
        assert [m.text for m in history.messages if "broken" in m.text] == []


def test_the_reply_before_a_blocked_message_is_still_shown() -> None:
    """The log begins with the hook's note, which was taken for the end of that reply."""
    whole = _numbered(
        *(_user("one"), _says("yes"), _end()),
        *(_user("secret"), _says(HOOK_BLOCKED_NOTE + "no"), _end()),
        *(_user("two"), _says("fine"), _end()),
    )
    talk = [
        *(ChatMessage(role="user", content="one"), ChatMessage(role="assistant", content="yes")),
        *(ChatMessage(role="user", content="two"), ChatMessage(role="assistant", content="fine")),
    ]
    history = restorable_history(SID, talk, whole[4:])
    assert [m.text for m in history.messages] == ["one", "yes"]
