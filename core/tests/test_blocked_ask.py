"""TD-5607: a blocked step says what the user must do, or what else it waits for.

``ask`` and ``waits_for`` are sentences to the person, the reason in ``note`` stays the
agent's. The ending says the sentence, and the questions at the end of a job ask for one.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import GOAL, Chat, call, named, say, write
from tests.test_ending_table import project
from tstd.goal_end import (
    ASK_USER_ONCE,
    FORMS,
    NEEDS_USER_NOTE,
    WRITE_WHEN_READY,
    GoalSaid,
    ask_again,
    asks_for_goal,
    question,
    read_goal,
    review_part,
)
from tstd.goal_steps import item_check_question, item_question, step_question
from tstd.protocol import TaskListItem
from tstd.task_list import (
    ListRefused,
    SentItem,
    change_list,
    cut_text,
    read_call,
    read_changes,
    render_item,
    said_of,
)
from tstd.tools.task_list import PUNCH_LIST_DESCRIPTIONS, TASK_LIST_DESCRIPTIONS, TASK_LIST_TOOL
from tstd.turn_outcome import blocked_reason

__all__ = ["project"]

ONLINE, YEAR = "Put the page online", "Which year should the prices be from?"
BANK = "The bank's letter, by Friday"


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    yield chat
    await chat.close()


def blocked(**says: Any) -> TaskListItem:
    return TaskListItem(content=ONLINE, status="blocked", **says)


def changed(item: TaskListItem, **says: Any) -> TaskListItem:
    """*item* after a call that sends *says* of it."""
    merged = change_list([item], read_changes([{"n": 1, **says}], None)[0])
    assert merged is not None
    return merged.items[0]


def sent(**says: Any) -> TaskListItem:
    """An item as it comes with a whole list."""
    return read_call([{"content": ONLINE, **says}], None)[0][0]


# ── The two fields ───────────────────────────────────────────────────────


def test_a_blocked_step_keeps_the_sentence_to_the_user_beside_its_reason() -> None:
    says = {"status": "blocked", "note": "no year given", "ask": f" {YEAR}\n"}
    for item in (sent(**says), changed(TaskListItem(content=ONLINE), **says)):
        assert (item.note, item.ask, item.waits_for) == ("no year given", YEAR, None)
        assert (
            render_item(1, item) == f"1. [blocked] {ONLINE} | reason: no year given | ask: {YEAR}"
        )
        assert said_of(item) == f"no year given {YEAR}"
    waits = sent(status="blocked", note="sent today", waits_for=BANK)
    assert waits.waits_for == BANK
    assert render_item(2, waits).endswith(f" | reason: sent today | waits for: {BANK}")


def test_no_other_step_asks_for_anything() -> None:
    for status in ("pending", "in_progress", "done"):
        item = sent(status=status, ask=YEAR, waits_for=BANK)
        assert (item.ask, item.waits_for) == (None, None)
        item = changed(blocked(note="why", ask=YEAR), status=status, waits_for=BANK)
        assert (item.ask, item.waits_for) == (None, None)
    item = sent(status="dropped", note="not wanted", ask=YEAR)
    assert item.ask is None


def test_what_a_step_asks_for_stays_until_it_is_said_anew() -> None:
    item = blocked(note="no year given", ask=YEAR)
    assert changed(item, check="open the page").ask == YEAR
    assert changed(item, status="blocked").ask == YEAR
    other = changed(item, waits_for=BANK)
    assert (other.ask, other.waits_for, other.note) == (None, BANK, "no year given")


def test_the_reason_is_still_what_a_blocked_step_needs() -> None:
    with pytest.raises(ListRefused):
        read_call([{"content": ONLINE, "status": "blocked", "ask": YEAR}], None)
    # And no step is refused for want of a sentence to the user.
    assert sent(status="blocked", note="no year given").ask is None


def test_a_sentence_too_long_is_cut_and_the_agent_told() -> None:
    task = {"n": 1, "status": "blocked", "note": "why", "ask": "y" * 400}
    item = changed(TaskListItem(content=ONLINE), **{k: v for k, v in task.items() if k != "n"})
    assert item.ask is not None and len(item.ask) == 300
    assert "item 1's ask (400 characters, 300 fit)" in cut_text([task])


def test_a_list_read_back_from_a_result_has_the_same_steps() -> None:
    """After a compaction the list may be read from what an older call answered."""
    from tstd.task_list import _with_kept

    steps = [
        blocked(note="no year given", ask=YEAR),
        TaskListItem(content="Ask the bank", status="blocked", note="sent", waits_for=BANK),
        TaskListItem(content="Write it", status="blocked", note="both", ask=YEAR, waits_for=BANK),
        TaskListItem(content="Old", status="done", check="open it", note="a | b"),
    ]
    text = "\n".join(render_item(n, step) for n, step in enumerate(steps, 1))
    assert _with_kept([], text) == steps


def test_a_new_item_of_a_change_takes_both() -> None:
    entry = SentItem(n=0, content=ONLINE, status="blocked", note="why", ask=YEAR)
    assert entry.new(ONLINE).ask == YEAR
    merged = change_list([], [entry])
    assert merged is not None and merged.items == [entry.new(ONLINE)]


# ── What the ending says ─────────────────────────────────────────────────


def test_the_ending_says_the_sentence_to_the_user() -> None:
    assert blocked_reason(blocked(note="no year given")) == "no year given"
    assert blocked_reason(blocked(note="no year given", ask=YEAR)) == YEAR
    assert blocked_reason(blocked(note="why", ask=YEAR, waits_for=BANK)) == YEAR
    waits = blocked(note="why", waits_for=BANK)
    assert blocked_reason(waits) == f"{BANK}. {WRITE_WHEN_READY}"
    waits = blocked(note="why", waits_for="It comes on Friday.")
    assert blocked_reason(waits) == f"It comes on Friday. {WRITE_WHEN_READY}"
    longest = blocked(note="why", waits_for="y" * 300)
    assert len(blocked_reason(longest) or "") < 500


async def test_a_question_reaches_the_ending(chat: Chat) -> None:
    tasks = [
        {"content": "Write the page", "status": "done"},
        {"content": ONLINE, "status": "blocked", "note": "no year given", "ask": YEAR},
    ]
    ended = await chat.send(
        "Put the page online",
        call("task_list", tasks=tasks, goal=GOAL),
        write(),
        say(f"The page is written.\n\nGoal: needs the user, {YEAR}"),
    )
    assert ended.outcome == "needs_you"
    assert [(n.kind, n.text, n.reason) for n in ended.needs if n.kind == "blocked"] == [
        ("blocked", ONLINE, YEAR)
    ]


async def test_what_comes_by_itself_is_not_put_down_as_a_need_of_the_user(chat: Chat) -> None:
    """Nothing wakes the agent then, so the ending says to write to it."""
    line = f"Goal: waiting, {BANK}."
    ended = await chat.send(
        "Send the letter and wait for the answer",
        write(),
        *[say(f"The letter is out. Look {n}.\n\n{line}") for n in range(4)],
    )
    assert (ended.outcome, named(ended)) == ("needs_you", [("blocked", BANK)])
    assert ended.needs[0].reason == WRITE_WHEN_READY != NEEDS_USER_NOTE


async def test_a_new_reason_takes_the_place_of_the_old_question(chat: Chat) -> None:
    chat.session.task_list = [blocked(note="no year given", ask=YEAR)]
    ended = await chat.send(
        f"{ONLINE}, the year is 2024",
        write(),
        *[
            say(f"Look {n}.\n\nGoal: needs the user, {ONLINE}: the password of the server")
            for n in range(4)
        ],
    )
    (item,) = chat.session.task_list
    assert (item.note, item.ask) == ("the password of the server", None)
    assert [n.reason for n in ended.needs if n.text == ONLINE] == ["the password of the server"]


# ── What the agent is asked for ──────────────────────────────────────────


def test_the_tool_asks_for_the_sentence() -> None:
    fields = TASK_LIST_TOOL.parameters["properties"]["tasks"]["items"]["properties"]
    assert {"ask", "waits_for"} <= set(fields)
    for texts in (TASK_LIST_DESCRIPTIONS, PUNCH_LIST_DESCRIPTIONS):
        for mode in ("enforce", "end_check"):
            assert "A blocked one also has ask" in texts[mode]
            assert "your replies tell neither of steps nor of the goal" in texts[mode]
            # The question comes with the answer to the call, once.
            assert "not closer" not in texts[mode]


@pytest.mark.parametrize("sent_on", [False, True])
def test_every_question_at_the_end_asks_for_a_new_reply_and_for_one_line(sent_on: bool) -> None:
    for note in (
        review_part("", sent_on=sent_on),
        ask_again("", sent_on=sent_on),
        question("", sent_on=sent_on),
    ):
        assert asks_for_goal(note) and note.endswith(FORMS)
        assert 'write the line "New reply:"' in note
        assert "which only TST Desk reads" in note
        assert "how each item was checked" not in note
    assert asks_for_goal(ASK_USER_ONCE)


def test_a_form_sent_back_as_it_was_given_is_no_answer() -> None:
    first, *others = FORMS.split("\n")
    assert read_goal(first) == GoalSaid("met")
    assert len(others) == 3
    assert [read_goal(f"The page is done.\n\n{line}") for line in others] == [None] * 3


def test_a_question_about_a_step_is_told_apart_by_its_words() -> None:
    """The filter knows by them that the first line of the next reply is for the app."""
    from tstd.reply_sides import _ASKS_STEP

    for asks in (item_question, item_check_question):
        assert _ASKS_STEP in asks(None, [ONLINE]).lower()
    assert _ASKS_STEP in step_question(None).lower()
    for text in (step_question(None), item_question(None, [ONLINE])):
        assert "Weigh it in your thinking" in text and "which only TST Desk reads" in text
