"""TD-5574: a helper's note in the chat is no message of the person.

A background helper leaves its result as a user message that the window never
shows (TD-5299). It was counted as one of the person's, so an edit of a later
message cut the chat at the note, and the answer to the note was lost.
"""

from __future__ import annotations

from pathlib import Path

from tstd.chat_history import history_before_window
from tstd.compaction import maybe_compact, summary_user_turns, window_user_turns
from tstd.context.tokens import HeuristicTokenCounter
from tstd.protocol import UserTurn
from tstd.provider import ChatMessage
from tstd.session import Session
from tstd.worker_jobs import WorkerJob


def _note() -> ChatMessage:
    job = WorkerJob(id="w-1", call_id="c", label="look", kind="explore", task="t", agent=None)
    job.state, job.summary = "done", "all fine"
    return ChatMessage(role="user", content=job.note(), steer=True)


def _chat() -> list[ChatMessage]:
    """Two messages of the person; the helper's note came during the first turn."""
    return [
        ChatMessage(role="system", content="the prompt"),
        ChatMessage(role="user", content="question one"),
        ChatMessage(role="assistant", content="I sent a helper"),
        _note(),
        ChatMessage(role="assistant", content="it says all is fine"),
        ChatMessage(role="user", content="question two"),
        ChatMessage(role="assistant", content="answer two"),
    ]


def test_the_note_has_no_number() -> None:
    assert window_user_turns(_chat()) == [1, 5]


async def test_an_edit_behind_the_note_keeps_the_note_and_its_answer(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    session.conversation = _chat()
    reset = await session.fork_from(1, "question two, better")
    assert not isinstance(reset, str)
    assert session.conversation == _chat()[:5]


async def test_going_back_to_the_first_version_restores_all_of_it(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    session.conversation = _chat()
    await session.fork_from(1, "question two, better")
    session._drain_user_queue()  # its turn, as the loop leaves it
    session.conversation += [ChatMessage(role="user", content="question two, better")]
    reset = await session.set_branch(1, 0)
    assert not isinstance(reset, str)
    assert (reset.content, reset.user_turns) == ("question two", 2)
    assert session.conversation == _chat()


def test_a_summary_does_not_count_the_note() -> None:
    from tests.test_compaction import tiny_tier

    chat = [*_chat()]
    for n in range(3, 6):
        chat += [ChatMessage(role="user", content=f"question {n} " + "x" * 400)]
        chat += [ChatMessage(role="assistant", content="answer " + "y" * 400)]
    compacted, stats = maybe_compact(chat, tiny_tier(), HeuristicTokenCounter())
    assert stats is not None
    summary = compacted[1]
    assert summary_user_turns(summary) == 3 == stats.dropped_user_turns
    assert len(window_user_turns(compacted)) == 5


def test_the_restored_past_does_not_show_the_note_as_the_persons_words() -> None:
    window = [UserTurn(session_id="s", turn_id="t2", content="question two", seq=50)]
    history = history_before_window("s", _chat(), window)
    assert history.user_turns == 1
    shown = [(row.role, row.text) for row in history.messages]
    assert shown == [
        ("user", "question one"),
        ("assistant", "I sent a helper"),
        ("assistant", "it says all is fine"),
    ]


def test_a_persons_own_message_that_looks_like_a_note_still_counts() -> None:
    said = ChatMessage(role="user", content="[Worker w-1 (look)] what is this line?")
    assert window_user_turns([ChatMessage(role="system", content="p"), said]) == [1]
