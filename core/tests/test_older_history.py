"""TD-5597: what the first frame of an old chat had no room for is asked for in parts.

Whatever stands between the parts and the frame, together they are the chat: nothing twice,
nothing missing, in order.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from tests.test_attach_history import SID, _client, _daemon, _recv
from tests.test_earlier_messages import PROMPT, _both, _head, _Log, _summary
from tstd import chat_history_rows, earlier_messages, older_history
from tstd.chat_history import restorable_history
from tstd.chat_history_rows import MAX_ROWS, TEXT_CAP
from tstd.earlier_messages import Earlier, add_events, with_earlier
from tstd.hooks import HOOK_BLOCKED_NOTE
from tstd.logging import REDACTED
from tstd.older_history import history_part, offered
from tstd.protocol import (
    AssistantDelta,
    ConversationHistory,
    DaemonEvent,
    HistoryMessage,
    HistoryPart,
    UserTurn,
)
from tstd.provider import ChatMessage, FunctionCall, ToolCall
from tstd.session_persist import SessionPersist
from tstd.session_store import SessionStore


@pytest.fixture
def little_room(monkeypatch: pytest.MonkeyPatch) -> None:
    """A frame holds 100 characters: about five turns of a question and an answer."""
    for module in (chat_history_rows, earlier_messages, older_history):
        monkeypatch.setattr(module, "TOTAL_CAP", 100)


def _frame(
    conversation: list[ChatMessage], earlier: Earlier | None, window: Sequence[DaemonEvent]
) -> ConversationHistory:
    history = with_earlier(restorable_history(SID, conversation, window), earlier, window)
    return offered(history, conversation, earlier, window)


def _all(
    frame: ConversationHistory,
    conversation: list[ChatMessage],
    earlier: Earlier | None,
    window: Sequence[DaemonEvent],
) -> tuple[list[HistoryMessage], int]:
    """The frame's messages with every older part in front, and how many parts there were."""
    rows, older, parts = list(frame.messages), frame.older, 0
    while older is not None:
        part = history_part(SID, conversation, earlier, window, older)
        assert part is not None and part.messages and part.part == older
        rows, older, parts = [*part.messages, *rows], part.older, parts + 1
        assert parts < 100
    return rows, parts


def _texts(rows: Sequence[HistoryMessage]) -> list[str]:
    return [row.text.split("\n")[0] for row in rows if row.role != "summary"]


def _turns(first: int, last: int) -> list[str]:
    return [text for n in range(first, last) for text in (f"question {n}", f"answer {n}")]


def _log(turns: int) -> list[DaemonEvent]:
    log = _Log()
    for n in range(turns):
        log.turn(n)
    return log.events


def _steps(turn: int, count: int) -> list[ChatMessage]:
    return [
        ChatMessage(
            role="assistant",
            content=f"look {n}",
            tool_calls=[ToolCall(id=f"c{turn}-{n}", function=FunctionCall("fs_read", "{}"))],
        )
        for n in range(count)
    ]


@pytest.mark.usefixtures("little_room")
def test_the_messages_in_front_of_a_summary_come_in_parts() -> None:
    events = _log(20)
    window, earlier = events[-7:], add_events(None, events[:-7])
    conversation = [PROMPT, _summary(18), *_both(18), *_both(19)]
    frame = _frame(conversation, earlier, window)
    assert frame.truncated and frame.older is not None
    assert len(frame.messages) < 6
    rows, parts = _all(frame, conversation, earlier, window)
    assert _texts(rows) == _turns(0, 19)
    assert parts > 1
    assert [row.role for row in rows].count("summary") == 1
    assert [row.user_index for row in rows if row.user_index is not None] == [18]


@pytest.mark.usefixtures("little_room")
def test_with_no_room_before_the_summary_the_part_ends_in_front_of_it() -> None:
    events = _log(9)
    window, earlier = events[-7:], add_events(None, events[:-7])
    long = ChatMessage(role="system", content=f"{_head(7)}\nIt is done. It is done. Good.")
    conversation = [PROMPT, long, *_both(7), *_both(8)]
    frame = _frame(conversation, earlier, window)
    assert frame.messages[0].role == "summary"
    assert frame.older == "z6"
    assert _texts(_all(frame, conversation, earlier, window)[0]) == _turns(0, 8)


@pytest.mark.usefixtures("little_room")
def test_a_summary_in_the_middle_leaves_no_hole_behind_it() -> None:
    """What fits is one piece, up to where the room ended, and the parts are what is left."""
    events = _log(14)
    window, earlier = events[-7:], add_events(None, events[:-7])
    conversation = [PROMPT, *_both(0), _summary(11), *_both(12), *_both(13)]
    frame = _frame(conversation, earlier, window)
    assert "question 0" not in _texts(frame.messages)
    assert _texts(_all(frame, conversation, earlier, window)[0]) == _turns(0, 13)


def test_the_steps_of_a_long_turn_come_in_parts_without_the_file() -> None:
    """A chat from before the file was kept: the frame begins in the middle of a reply."""
    log = _Log(first=5000)
    log.turn(3)
    conversation = [PROMPT, *_both(0), _both(1)[0], *_steps(1, 900), _both(1)[1], *_both(2)]
    conversation += _both(3)
    frame = _frame(conversation, None, log.events)
    assert len(frame.messages) == MAX_ROWS
    assert frame.older is not None and frame.older.startswith("a1.")
    rows, parts = _all(frame, conversation, None, log.events)
    looks = [f"look {n}" for n in range(900)]
    assert _texts(rows) == [*_turns(0, 1), "question 1", *looks, "answer 1", *_turns(2, 3)]
    assert parts == 2


def test_two_replies_that_say_the_same_are_told_apart() -> None:
    log = _Log(first=5000)
    log.turn(1)
    same = [ChatMessage(role="assistant", content="Done.") for _ in range(700)]
    conversation = [PROMPT, _both(0)[0], *same, *_both(1)]
    frame = _frame(conversation, None, log.events)
    rows, _ = _all(frame, conversation, None, log.events)
    assert _texts(rows) == ["question 0", *["Done."] * 700]


@pytest.mark.usefixtures("little_room")
def test_the_key_still_works_after_the_chat_went_on() -> None:
    """While the window was open the log let go of more, and a summary took the turns."""
    events = _log(30)
    before, window = add_events(None, events[: 9 * 7]), events[9 * 7 : 10 * 7]
    conversation = [PROMPT, *(m for n in range(10) for m in _both(n))]
    frame = _frame(conversation, before, window)
    assert frame.older is not None
    began = _texts(frame.messages)[0]
    later = [PROMPT, _summary(28), *_both(28), *_both(29)]
    rows, _ = _all(frame, later, add_events(None, events[: 28 * 7]), events[28 * 7 :])
    texts = _texts(rows)
    assert texts[texts.index(began) :] == _texts(frame.messages)
    assert [t for t in texts if t.startswith("question")] == [f"question {n}" for n in range(9)]


@pytest.mark.usefixtures("little_room")
def test_turns_nobody_can_number_come_in_parts_too() -> None:
    log = _Log(first=400)
    for n in range(2, 16):
        log.turn(n)
    window, earlier = log.events[-7:], add_events(None, log.events[:-7])
    assert earlier.next_turn is None
    conversation = [PROMPT, _summary(14), *_both(14), *_both(15)]
    frame = _frame(conversation, earlier, window)
    assert frame.older is not None and frame.older.startswith("s")
    rows, parts = _all(frame, conversation, earlier, window)
    assert _texts(rows) == _turns(2, 15)
    assert parts > 1


def test_turns_counted_back_from_the_log_stand_where_the_first_frame_puts_them() -> None:
    """An older version threw the chat's first events away, so the file has no numbers."""
    log = _Log(first=400)
    for n in range(2, 6):
        log.turn(n)
    window, earlier = log.events[-7:], add_events(None, log.events[:-7])
    assert earlier.next_turn is None
    conversation = [PROMPT, _summary(3), _both(3)[0], *_steps(3, 700), _both(3)[1]]
    conversation += [*_both(4), *_both(5)]
    frame = _frame(conversation, earlier, window)
    assert _texts(frame.messages)[:4] == ["question 2", "answer 2", "question 3", "look 303"]
    # The two turns before are gone: that is said, and nothing is offered.
    assert (frame.truncated, frame.older) == (True, None)


@pytest.mark.usefixtures("little_room")
def test_the_last_part_says_that_the_chat_had_more() -> None:
    log = _Log(first=400)
    for n in range(2, 12):
        log.turn(n)
    window, earlier = log.events[-7:], add_events(None, log.events[:-7])
    conversation = [PROMPT, _summary(10), *_both(10), *_both(11)]
    frame = _frame(conversation, earlier, window)
    parts, older = [], frame.older
    while older is not None:
        part = history_part(SID, conversation, earlier, window, older)
        assert part is not None and part.messages
        parts, older = [*parts, part], part.older
    assert [part.truncated for part in parts] == [True] * len(parts)
    assert parts[-1].messages[0].text == "question 2"


def test_a_first_message_that_a_hook_blocked_is_not_lost() -> None:
    log = _Log()
    log.add(UserTurn(session_id=SID, turn_id="t", content="stopped", seq=1))
    note = AssistantDelta(session_id=SID, delta=f"{HOOK_BLOCKED_NOTE} no", response_id="n", seq=1)
    log.add(note)
    log.turn(0)
    log.turn(1)
    earlier = add_events(None, log.events[:-7])
    conversation = [PROMPT, _summary(1), *_both(1)]
    part = history_part(SID, conversation, earlier, log.events[-7:], "t1")
    assert part is not None and not part.truncated
    assert _texts(part.messages)[0] == "stopped"
    assert _texts(part.messages)[-2:] == ["question 0", "answer 0"]


def test_a_chat_that_fits_has_no_older_part() -> None:
    events = _log(3)
    conversation = [PROMPT, *(m for n in range(3) for m in _both(n))]
    frame = _frame(conversation, add_events(None, events[:-7]), events[-7:])
    assert (frame.truncated, frame.older) == (False, None)
    assert all(row.whole is None for row in frame.messages)


@pytest.mark.parametrize("part", ["", "q", "t99", "a1", "s77", "w0123456789abcdef", "z-1"])
def test_a_key_that_means_nothing_gets_nothing(part: str) -> None:
    conversation = [PROMPT, *_both(0)]
    found = history_part(SID, conversation, None, [], part)
    assert found is None or part == "a1"


def test_a_message_that_was_cut_comes_whole() -> None:
    secret = "sk-ant-api03-" + "a1B2" * 24
    long = f"Read this. {'word ' * 9_000}{secret} the end"
    events: list[DaemonEvent] = [UserTurn(session_id=SID, turn_id="t", content="now", seq=9)]
    conversation = [
        PROMPT,
        ChatMessage(role="user", content=long),
        ChatMessage(role="assistant", content="x" * (TEXT_CAP + 1)),
        ChatMessage(role="user", content="now"),
    ]
    frame = _frame(conversation, None, events)
    mine, reply = frame.messages
    assert len(mine.text) <= TEXT_CAP + 2
    assert mine.whole is not None and reply.whole is not None
    whole = history_part(SID, conversation, None, events, mine.whole)
    assert whole is not None
    [row] = whole.messages
    assert row.text == long.replace(secret, REDACTED)
    assert (row.role, row.user_index, row.masked, row.whole) == ("user", 0, True, None)
    again = history_part(SID, conversation, None, events, reply.whole)
    assert again is not None and len(again.messages[0].text) == TEXT_CAP + 1


def test_a_cut_message_that_only_the_file_has_comes_whole() -> None:
    log = _Log()
    long = "word " * 9_000 + "end"
    log.add(UserTurn(session_id=SID, turn_id="t0", content=long, seq=1))
    log.turn(1)
    conversation = [PROMPT, _summary(1), *_both(1)]
    earlier = add_events(None, log.events[:1])
    frame = _frame(conversation, earlier, log.events[1:])
    key = frame.messages[0].whole
    assert key is not None
    whole = history_part(SID, conversation, earlier, log.events[1:], key)
    assert whole is not None and whole.messages[0].text == long


async def test_a_window_asks_for_the_rest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (chat_history_rows, earlier_messages, older_history):
        monkeypatch.setattr(module, "TOTAL_CAP", 100)
    data_dir, workspace = tmp_path / "data", tmp_path / "ws"
    data_dir.mkdir()
    workspace.mkdir()
    await SessionStore(data_dir).upsert(SID, str(workspace), "idle")
    persist = SessionPersist(data_dir, log_max_events=20)
    persist.prepare(SID)
    for event in _log(20):
        persist.append_event(SID, event)
    persist.save_conversation(SID, [PROMPT, _summary(19), *_both(19)])
    async with _daemon(data_dir) as daemon, _client(daemon, ["history"]) as ws:
        await ws.send(json.dumps({"type": "attach", "session_id": SID, "from_seq": 1}))
        while (frame := await _recv(ws))["type"] != "conversation_history":
            pass
        rows, older = frame["messages"], frame["older"]
        assert frame["truncated"]
        while older is not None:
            ask = {"type": "load_history", "session_id": SID, "part": older}
            await ws.send(json.dumps(ask))
            while (part := await _recv(ws))["type"] != "history_part":
                pass
            HistoryPart.model_validate(part)
            rows, older = [*part["messages"], *rows], part["older"]
        mine = [row["text"] for row in rows if row["role"] == "user"]
        assert mine == [f"question {n}" for n in range(len(mine))]
        assert len(mine) > 15
        await ws.send(json.dumps({"type": "load_history", "session_id": SID, "part": "t99"}))
        while (answer := await _recv(ws))["type"] != "error":
            pass
        assert (answer["code"], answer["in_reply_to"]) == ("history_not_found", "load_history")
