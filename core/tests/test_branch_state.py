"""The goal and the to-do list after an edit, once the chat was made smaller (TD-5524).

A chat with a small window clears its old tool results to make room. The goal and
the list are read from the calls that set them, and only a result that says it was
saved counts: cleared, an edited message lost both. A chat summarised by hand kept
too much instead: the summary carries the goal of the moment, also when that goal
belongs to the message that is edited afterwards.

Each test runs a chat through the real agent loop.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.chat_turns import Chat, call, listed, say, shell, write
from tests.test_context_fit import _tier
from tests.test_ending_table import project
from tstd.branch_log import branch_events
from tstd.compaction_text import FOLD_HEADER, is_summary
from tstd.config import ClearToolResultsConfig
from tstd.context.tokens import HeuristicTokenCounter
from tstd.context_clear import clear_stale_tool_results, is_cleared
from tstd.mock import Script
from tstd.protocol import UserTurn
from tstd.provider import ChatMessage, content_as_text
from tstd.task_list import fold_summary

__all__ = ["project"]
pytestmark = pytest.mark.goal_gate

MENU = "Write a menu for the pizzeria with six pizzas and their prices."
PACKING = "Write a packing list for a week of camping with two children."
QUESTION = "What kind of files are these?"
OVEN = ("Write the large pizzas", "blocked", "No price for the large ones")


def _goal(request: str) -> dict[str, str]:
    return {"request": request, "quality": "It is all there.", "check": "Read it back."}


def _work(goal: str) -> list[Script]:
    item = "Write the file"
    return [
        listed((item, "in_progress"), OVEN, goal=_goal(goal)),
        *[write(goal), call("fs_read", path="notes.py"), listed((item, "done"), OVEN)],
        *[say("It is written.")] * 4,
    ]


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    yield chat
    await chat.close()


def _clear(chat: Chat) -> int:
    """Clear every old tool result, as the loop does over its budget. How many went."""
    everything = ClearToolResultsConfig(keep_recent_tool_results=0, clear_at_least_tokens=0)
    messages = chat.session.conversation
    small = _tier(4096, 512)
    messages[:], _ = clear_stale_tool_results(messages, small, HeuristicTokenCounter(), everything)
    return sum(map(is_cleared, messages))


async def _read_much(chat: Chat, message: str) -> None:
    (chat.root / "long.md").write_text("a line of notes\n" * 1500)
    await chat.send(message, call("fs_read", path="long.md"), say("They are notes."))


def _steps(chat: Chat) -> list[tuple[str, str]]:
    return [(item.content, item.status) for item in chat.session.task_list]


def _asked(chat: Chat) -> list[str]:
    """The messages of the branch the chat is on, as its log has them."""
    events = branch_events(chat.session.event_log.all_events)
    return [event.content for event in events if isinstance(event, UserTurn)]


# ── Old tool results were cleared ────────────────────────────────────────


async def test_the_goal_and_the_steps_survive_the_clearing(chat: Chat) -> None:
    await chat.send(MENU, *_work("A menu"))
    before = _steps(chat)
    assert before == [("Write the file", "done"), OVEN[:2]]
    await _read_much(chat, QUESTION)
    await chat.send("And how many are there?", say("One."))
    assert _clear(chat) > 0
    await chat.edit(2, "And how long are they?", say("Long."))
    assert (chat.goal(), _steps(chat)) == ("A menu", before)
    await chat.branch(2, 0)
    assert (chat.goal(), _steps(chat)) == ("A menu", before)


async def test_a_list_that_was_refused_is_not_read_as_saved(chat: Chat) -> None:
    """The refusal is the last call on record: what was saved before it still holds."""
    refused = listed(("Write the wine list", "blocked"), goal=_goal("A wine list"))
    await chat.send(MENU, *_work("A menu"))
    before = _steps(chat)
    await chat.send("Is there wine too?", refused, *[say("No.")] * 4)
    assert (chat.goal(), _steps(chat)) == ("A menu", before)
    await _read_much(chat, QUESTION)
    await chat.send("And how many are there?", say("One."))
    assert _clear(chat) > 0
    await chat.edit(3, "And how long are they?", say("Long."))
    assert (chat.goal(), _steps(chat)) == ("A menu", before)


# ── The chat was summarised by hand ──────────────────────────────────────


@pytest.mark.parametrize("restarted", [False, True])
async def test_the_edited_job_takes_its_goal_and_steps_along(chat: Chat, restarted: bool) -> None:
    await chat.send(QUESTION, say("They are notes."))
    await chat.send(MENU, *_work("A menu"))
    assert await chat.session.compact_now() is None
    if restarted:
        await chat.restart()
        await chat.send("Thanks", say("You are welcome."))
    await chat.edit(1, PACKING, say("How many days will you be away?"))
    assert (chat.goal(), _steps(chat)) == (None, [])
    assert "A menu" not in "".join(content_as_text(m.content) for m in chat.session.conversation)
    await chat.branch(1, 0)
    assert chat.goal() == "A menu"
    assert "Write the large pizzas" in dict(_steps(chat))


async def test_what_an_earlier_job_set_stays_in_the_summary(chat: Chat) -> None:
    await chat.send(MENU, *_work("A menu"))
    before = _steps(chat)
    await chat.send(PACKING, *_work("A packing list"))
    assert await chat.session.compact_now() is None
    await chat.edit(1, "Is it all in one file?", say("Yes, in notes.py."))
    assert (chat.goal(), _steps(chat)) == ("A menu", before)
    summary = next(content_as_text(m.content) for m in chat.session.conversation if is_summary(m))
    assert "Goal: A menu\n" in summary
    assert "A packing list" not in summary


async def test_a_summary_does_not_keep_the_plan_of_an_edited_message(chat: Chat) -> None:
    """Also when the plan of the chat is the same before and after the edit."""
    await chat.send(MENU, *_work("A menu"))
    before = _steps(chat)
    await chat.send(PACKING, *_work("A packing list"))
    assert await chat.session.compact_now() is None
    await chat.send("Go on with the menu.", *_work("A menu"))
    await chat.edit(1, "Is it all in one file?", say("Yes, in notes.py."))
    assert (chat.goal(), _steps(chat)) == ("A menu", before)
    summary = next(content_as_text(m.content) for m in chat.session.conversation if is_summary(m))
    assert "Goal: A menu\n" in summary
    assert "A packing list" not in summary


async def test_a_message_sent_while_a_turn_ran_counts_as_the_window_counts_it(chat: Chat) -> None:
    """The window numbers it like any other, so message 2 is the menu here."""

    async def also() -> None:
        for _ in range(500):
            if chat.session.steering_turn:
                break
            await asyncio.sleep(0.01)
        await chat.session.add_user_message("And how many are there?", steer=True)

    sent = asyncio.create_task(also())
    await chat.send(QUESTION, shell("sleep 0.5"), say("They are notes, one of them."))
    await sent
    await chat.send(MENU, *_work("A menu"))
    await chat.edit(2, PACKING, say("How many days will you be away?"))
    assert _asked(chat) == [QUESTION, "And how many are there?", PACKING]
    assert (chat.goal(), _steps(chat)) == (None, [])
    await chat.edit(1, "And how long are they?", say("Long."))
    assert _asked(chat) == [QUESTION, "And how long are they?"]


async def test_the_steps_of_a_long_turn_that_was_folded_come_back(chat: Chat) -> None:
    """The fold's note has the goal in words, and the steps only for the model."""
    await chat.send(MENU, *_work("A menu"))
    before = _steps(chat)
    note = f"{FOLD_HEADER}\n{fold_summary(chat.session)}"
    messages = chat.session.conversation
    messages[2:-1] = [ChatMessage(role="system", content=note)]
    await chat.send(PACKING, listed(("Pack the tent", "done"), goal=_goal("A tent")), say("Done."))
    # The blocked step of the menu stays on the list.
    packed = {"Pack the tent": "done", OVEN[0]: OVEN[1]}
    assert dict(_steps(chat)) == packed
    await chat.edit(1, "Is it all in one file?", say("Yes, in notes.py."))
    assert (chat.goal(), _steps(chat)) == ("A menu", before)
    await chat.branch(1, 0)
    assert (chat.goal(), dict(_steps(chat))) == ("A tent", packed)


async def test_a_log_that_lost_its_start_leaves_the_summarys_goal(chat: Chat) -> None:
    """Nothing says what held before the edited message, so what the summary says stays."""
    await chat.send(QUESTION, say("They are notes."))
    await chat.send(MENU, *_work("A menu"))
    assert await chat.session.compact_now() is None
    log = chat.session.event_log
    log.replace(log.all_events[3:])
    await chat.edit(1, PACKING, say("How many days will you be away?"))
    assert chat.goal() == "A menu"
