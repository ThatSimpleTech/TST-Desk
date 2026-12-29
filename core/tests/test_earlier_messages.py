"""TD-5574: the person's messages and each reply's last text outlive the log's window.

The log keeps its newest events and a compaction folds the model's copy into a summary:
after both, a long chat's own earlier messages were gone from the screen for good.
"""

from __future__ import annotations

from typing import Any

from tests.test_attach_history import SID
from tstd.chat_history import restorable_history
from tstd.compaction_text import summary_header
from tstd.earlier_messages import Earlier, add_events, with_earlier
from tstd.logging import REDACTED
from tstd.protocol import (
    AssistantDelta,
    AssistantRetract,
    ConversationReset,
    DaemonEvent,
    ToolCall,
    ToolResult,
    TurnComplete,
    UserTurn,
)
from tstd.provider import ChatMessage


class _Log:
    """Events numbered as a chat's log numbers them."""

    def __init__(self, first: int = 1) -> None:
        self.events: list[DaemonEvent] = []
        self._next = first

    def add(self, *events: DaemonEvent) -> None:
        for event in events:
            event.seq = self._next
            self._next += 1
            self.events.append(event)

    def turn(self, n: int, *, steps: int = 1) -> None:
        self.add(UserTurn(session_id=SID, turn_id=f"t{n}", content=f"question {n}", seq=1))
        for step in range(steps):
            call = f"c{n}-{step}"
            self.add(
                AssistantDelta(session_id=SID, delta=f"look {n}", response_id=f"{call}r", seq=1),
                ToolCall(session_id=SID, tool_call_id=call, name="fs_read", arguments={}, seq=1),
                ToolResult(session_id=SID, tool_call_id=call, status="success", output="x", seq=1),
            )
        self.add(
            AssistantDelta(session_id=SID, delta="answer ", response_id=f"r{n}", seq=1),
            AssistantDelta(session_id=SID, delta=f"{n}", response_id=f"r{n}", seq=1),
            TurnComplete(session_id=SID, tokens=1, cost=0.0, tier="brain", duration=1.0, seq=1),
        )


def _said(earlier: Earlier) -> list[tuple[int | None, str]]:
    return [(row.turn, row.said) for row in earlier.rows]


def test_the_messages_and_the_last_text_of_each_reply_are_kept() -> None:
    log = _Log()
    log.turn(0, steps=2)
    log.turn(1)
    earlier = add_events(None, log.events)
    assert _said(earlier) == [
        (0, "question 0"),
        (None, "answer 0"),
        (1, "question 1"),
        (None, "answer 1"),
    ]
    assert earlier.next_turn == 2


def test_a_reply_cut_by_the_window_goes_on_and_nothing_is_taken_twice() -> None:
    log = _Log()
    log.turn(0)
    whole = add_events(None, log.events)
    for cut in range(1, len(log.events)):
        first = add_events(None, log.events[:cut])
        assert add_events(first, log.events[cut:]) == whole
        # The log could not be rewritten: the same events come once more.
        assert add_events(first, log.events) == whole


def test_a_withdrawn_reply_and_an_edited_message_are_not_kept() -> None:
    log = _Log()
    log.turn(0)
    log.turn(1)
    log.add(
        ConversationReset(
            session_id=SID, user_index=1, sibling_index=1, sibling_count=2, content="new", seq=1
        ),
        UserTurn(session_id=SID, turn_id="t1b", content="new", seq=1),
        AssistantDelta(session_id=SID, delta="broken", response_id="a", seq=1),
        AssistantRetract(session_id=SID, response_id="a", reason="cut_off", seq=1),
        AssistantDelta(session_id=SID, delta="fine", response_id="b", seq=1),
    )
    earlier = add_events(None, log.events)
    assert [said for _, said in _said(earlier)] == ["question 0", "answer 0", "new", "fine"]
    assert earlier.next_turn == 2
    # The version from before is chosen again: it has two turns, and this one's words.
    log.add(
        ConversationReset(
            session_id=SID,
            user_index=1,
            sibling_index=0,
            sibling_count=2,
            content="question 1",
            user_turns=2,
            seq=1,
        )
    )
    back = add_events(None, log.events)
    assert [said for _, said in _said(back)] == ["question 0", "answer 0", "question 1"]
    assert back.next_turn == 2


def _head(turns: int) -> str:
    return summary_header(turns)[0]


def _summary(turns: int) -> ChatMessage:
    return ChatMessage(role="system", content=f"{_head(turns)}\nWhat was done.")


PROMPT = ChatMessage(role="system", content="You are an agent.")


def _both(n: int) -> list[ChatMessage]:
    return [
        ChatMessage(role="user", content=f"question {n}"),
        ChatMessage(role="assistant", content=f"answer {n}"),
    ]


def _rows(events: list[DaemonEvent], kept: int, conversation: list[ChatMessage]) -> Any:
    window = events[-kept:]
    history = restorable_history(SID, [PROMPT, *conversation], window)
    return with_earlier(history, add_events(None, events[:-kept]), window)


def test_the_turns_a_summary_stands_for_come_back_in_front_of_it() -> None:
    log = _Log()
    for n in range(5):
        log.turn(n)
    conversation = [_summary(3), *_both(3), *_both(4)]
    history = _rows(log.events, 7, conversation)  # the window: the last turn
    assert [(m.role, m.text.split("\n")[0], m.user_index) for m in history.messages] == [
        ("user", "question 0", None),
        ("assistant", "answer 0", None),
        ("user", "question 1", None),
        ("assistant", "answer 1", None),
        ("user", "question 2", None),
        ("assistant", "answer 2", None),
        ("summary", _head(3), None),
        ("user", "question 3", 3),
        ("assistant", "answer 3", None),
    ]
    assert history.user_turns == 4 and not history.truncated


def test_a_summary_in_the_middle_gets_its_own_turns() -> None:
    log = _Log()
    for n in range(5):
        log.turn(n)
    conversation = [*_both(0), _summary(2), *_both(3), *_both(4)]
    history = _rows(log.events, 7, conversation)
    assert [m.text.split("\n")[0] for m in history.messages] == [
        *("question 0", "answer 0"),
        *("question 1", "answer 1", "question 2", "answer 2", _head(2)),
        *("question 3", "answer 3"),
    ]


def test_what_an_older_version_threw_away_is_not_made_up() -> None:
    """The first kept row is not the chat's first: numbered from the window back."""
    log = _Log(first=400)
    for n in range(2, 5):
        log.turn(n)
    earlier = add_events(None, log.events[:-7])
    assert earlier.next_turn is None
    history = _rows(log.events, 7, [_summary(3), *_both(3), *_both(4)])
    assert [m.text.split("\n")[0] for m in history.messages] == [
        *("question 2", "answer 2", _head(3)),
        *("question 3", "answer 3"),
    ]


def test_a_history_cut_for_its_size_still_begins_with_the_persons_messages() -> None:
    log = _Log()
    log.turn(0)
    log.turn(1)
    log.turn(2, steps=450)
    log.turn(3)
    steps = [ChatMessage(role="assistant", content=f"look {i}") for i in range(450)]
    conversation = [*_both(0), *_both(1), _both(2)[0], *steps, _both(2)[1], *_both(3)]
    window = log.events[-7:]
    alone = restorable_history(SID, conversation, window)
    assert alone.truncated and all(m.role == "assistant" for m in alone.messages)
    history = _rows(log.events, 7, conversation)
    assert [m.text for m in history.messages if m.role == "user"] == [
        *("question 0", "question 1", "question 2"),
    ]
    assert [m.text for m in history.messages].count("answer 2") == 1
    assert not history.truncated


def test_a_chat_whose_turns_cannot_be_numbered_still_shows_them() -> None:
    log = _Log()
    log.turn(0)
    log.turn(1)
    log.add(
        ConversationReset(
            session_id=SID, user_index=1, sibling_index=1, sibling_count=2, content="new", seq=1
        ),
        UserTurn(session_id=SID, turn_id="t1b", content="new", seq=1),
    )
    history = _rows(log.events, 2, [*_both(0), ChatMessage(role="user", content="new")])
    assert history.user_turns is None
    assert [m.text for m in history.messages] == [
        *("question 0", "answer 0", "question 1", "answer 1"),
    ]


def test_a_hidden_value_in_an_early_message_is_said_to_be_hidden_on_the_screen_only() -> None:
    """TD-5605: beside [REDACTED] stood nothing once the message came from ``earlier.json``,
    or from the saved conversation."""
    log = _Log()
    log.turn(0)
    question = log.events[0]
    assert isinstance(question, UserTurn)
    question.content, question.masked = f"use {REDACTED}", True  # as the log's scrub leaves it
    log.turn(1)
    log.turn(2)
    kept = add_events(None, log.events[:-7])
    earlier = Earlier.model_validate_json(kept.model_dump_json())
    window = log.events[-7:]

    def said(conversation: list[ChatMessage]) -> list[tuple[str, bool | None]]:
        history = restorable_history(SID, [PROMPT, *conversation], window)
        history = with_earlier(history, earlier, window)
        return [(m.text, m.masked) for m in history.messages if m.role == "user"]

    shown = [(f"use {REDACTED}", True), ("question 1", None)]
    # Only the file has them: a summary stands for their turns.
    assert said([_summary(2), *_both(2)]) == shown
    # The saved conversation has them itself, with the value in it.
    whole = [ChatMessage(role="user", content=f"use sk-proj-{'a1B2' * 8}"), _both(0)[1]]
    assert said([*whole, *_both(1), *_both(2)]) == shown
    # The person wrote the mask: the model read just that.
    whole[0] = ChatMessage(role="user", content=f"use {REDACTED}")
    history = restorable_history(SID, [PROMPT, *whole, *_both(1), *_both(2)], window)
    assert [m.masked for m in history.messages if m.role == "user"] == [None, None]
