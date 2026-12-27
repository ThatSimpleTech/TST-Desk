"""Work the chat has from before a message: asked about once, and never lost.

It is a step that is open or waits, an approved plan that is not carried out, or what a
job left without a clear end.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, Chat, left_before, listed, named, say, shell, write
from tests.test_shell_tools import _python
from tstd.plan_review import pin_plan
from tstd.protocol import TaskListItem
from tstd.provider import content_as_text
from tstd.task_list import set_task_list

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

PAGE, RATES = "Write page.html", "Live rates"
FOOTER = "Write footer.html"
PLAN = "1. Write page.html.\n2. Write test.html."
FORM = "the contact form"
CHECK = shell(_python("import sys; sys.exit(0)"))
MET = say("Goal: met")
NO = say("Not asked for")
restarts = pytest.mark.parametrize("restart", [False, True], ids=["", "after a restart"])
go_on = pytest.mark.parametrize("message", ["continue", "yes, continue", "finish it"])


@pytest.fixture
async def chat(tmp_path: Path) -> AsyncIterator[Chat]:
    chat = Chat(tmp_path)
    yield chat
    await chat.close()


async def _again(chat: Chat, restart: bool) -> None:
    if restart:
        await chat.restart()


async def _waits(chat: Chat) -> None:
    """A job whose second step needs the person."""
    steps = [(PAGE, "done"), (RATES, "blocked", "needs an API key")]
    script = [listed((PAGE, "in_progress"), goal=GOAL), write(path="page.html"), listed(*steps)]
    await chat.send("Build page.html with live rates.", *script, say("Built."), CHECK, MET)


def _missing(what: str) -> list:
    """The agent says that the goal is met without *what*, and again when it is asked."""
    return [say(f"{said}\n\nNot done: {what}\n\nGoal: met") for said in ("Built.", "Yes.")]


async def _unclear(chat: Chat) -> None:
    """A job without a list that ended with something missing."""
    script = [write(path="page.html"), CHECK, say("The page is there."), *_missing(FORM)]
    ended = await chat.send("Build page.html with a contact form.", *script)
    assert named(ended) == [("unclear", FORM)]


def _pinned(chat: Chat) -> str:
    return content_as_text(chat.mock.calls[0].messages[-1].content)


# ── Asked once ───────────────────────────────────────────────────────────


@restarts
async def test_it_is_asked_about_once_for_the_same_work(chat: Chat, restart: bool) -> None:
    await _waits(chat)
    ended = await chat.send("What is a port?", say("A number."), NO)
    assert (chat.kinds(), ended.outcome, named(ended)) == (["older_asked"], None, [])
    for message in ("Thanks!", "And what is a socket?"):
        await _again(chat, restart)
        ended = await chat.send(message, say("You are welcome to ask."))
        assert (chat.kinds(), ended.outcome, named(ended)) == ([], None, [])
        assert len(chat.mock.calls) == 1


async def test_nor_when_the_agent_did_not_answer_the_question(chat: Chat) -> None:
    await _waits(chat)
    ended = await chat.send("What is a port?", say("A number."), say("Shall I look up more?"))
    assert (named(ended), left_before(ended)) == ([], [("blocked", RATES)])
    await chat.send("No, thanks.", say("Fine."))
    assert (chat.kinds(), len(chat.mock.calls)) == ([], 1)


@restarts
async def test_it_is_asked_about_again_when_something_changed(chat: Chat, restart: bool) -> None:
    await _waits(chat)
    await chat.send("What is a port?", say("A number."), NO)
    steps = [(PAGE, "done"), (RATES, "blocked", "needs the key of the new shop")]
    await chat.send("continue", listed(*steps), say("I need another key."), CHECK, MET)
    await _again(chat, restart)
    await chat.send("What is a socket?", say("A door."), NO)
    assert chat.kinds() == ["older_asked"]


@restarts
async def test_a_message_that_names_a_step_is_asked_about_it_all_the_same(
    chat: Chat, restart: bool
) -> None:
    """The question came after "Thanks!"; now the message asks for the step, and gets words."""
    await set_task_list(chat.session, [TaskListItem(content=FORM)])
    await chat.send("Thanks!", say("You are welcome."), NO)
    assert chat.kinds() == ["older_asked"]
    await _again(chat, restart)
    work = [write(path="form.html"), CHECK, listed((FORM, "done"))]
    script = [say("Sure, both of us like it."), *work, say("The form is there."), CHECK, MET]
    ended = await chat.send("Now make the contact form, please.", *script)
    assert "older_asked" in chat.kinds()
    assert (chat.root / "form.html").exists()
    assert (ended.outcome, named(ended), left_before(ended)) == ("checked", [], [])


async def test_the_pinned_list_says_that_an_answer_means_going_on(chat: Chat) -> None:
    """The question does not come again, so the answer may come after it."""
    await _waits(chat)
    await chat.send("What is a port?", say("A number."), NO)
    key = [write(path="rates.html"), CHECK, say("The rates are live.")]
    await chat.send("It is in .env.", *key)
    line = "Waiting for the user: item 2. An answer to that in the message means going on with it."
    assert _pinned(chat).splitlines()[-1] == line


@restarts
@pytest.mark.parametrize("message", ["ok", "Can you go on?"])
async def test_the_next_step_is_a_promise_while_it_is_open_from_before(
    chat: Chat, message: str, restart: bool
) -> None:
    await set_task_list(chat.session, [TaskListItem(content=FOOTER)])
    await chat.send("How far did you get?", say("footer.html is still open."), NO)
    await _again(chat, restart)
    done = listed((FOOTER, "done"), goal=GOAL)
    work = [write(path="footer.html"), done, say("It is there."), CHECK, MET]
    ended = await chat.send(message, say("Okay, footer.html is next."), *work)
    assert (chat.kinds()[0], ended.outcome) == ("promise_asked", "checked")
    assert chat.steps() == [(FOOTER, "done")]


async def test_an_answer_that_says_what_comes_next_is_none_beside_an_open_step(chat: Chat) -> None:
    await set_task_list(chat.session, [TaskListItem(content=FOOTER)])
    answer = say("Dark mode shipped in May. The mobile app is next.")
    for kinds in (["older_asked"], []):
        ended = await chat.send("What does the roadmap say?", answer, NO)
        assert (chat.kinds(), ended.outcome) == (kinds, None)


# ── An approved plan ─────────────────────────────────────────────────────


@restarts
@go_on
async def test_an_open_plan_stays_named_and_continue_carries_it_out(
    chat: Chat, message: str, restart: bool
) -> None:
    await pin_plan(chat.session, PLAN)
    plan = [("left", "The approved plan")]
    ended = await chat.send("How long will it take?", say("An hour."), NO)
    assert (chat.kinds(), ended.outcome, left_before(ended)) == (["older_asked"], None, plan)
    await _again(chat, restart)
    ended = await chat.send("Thanks!", say("You are welcome."))
    assert (chat.kinds(), ended.outcome, left_before(ended)) == ([], None, plan)
    work = [write(path="page.html"), CHECK, say("It is there.")]
    ended = await chat.send(message, *work, MET)
    assert PLAN in chat.asked()[-1]
    assert (ended.outcome, named(ended), chat.session.plan_open) == ("checked", [], False)


@go_on
async def test_a_plan_the_turn_did_nothing_for_is_named(chat: Chat, message: str) -> None:
    await pin_plan(chat.session, PLAN)
    ended = await chat.send(message, *(say(f"Step {n} comes next.") for n in range(1, 5)))
    # No call was made, so the words are no promise; the message goes on with the plan.
    assert (chat.kinds(), ended.outcome) == (["compared"], None)
    assert named(ended)[1:] == [("left", "The approved plan")]
    ended = await chat.send("Thanks!", say("You are welcome."), NO)
    assert ("left", "The approved plan") in left_before(ended)


# ── What a job left without a clear end ──────────────────────────────────


@restarts
@go_on
async def test_what_is_missing_stays_until_a_note_named_it(
    chat: Chat, message: str, restart: bool
) -> None:
    await _unclear(chat)
    left = [("unclear", FORM)]
    await _again(chat, restart)
    ended = await chat.send("How big is it?", say("One line."), NO)
    assert (chat.kinds(), ended.outcome, left_before(ended)) == (["older_asked"], None, left)
    assert f'"{FORM}"' in chat.asked()[0]
    # Another job is met: that says nothing about the form.
    blue = [write("blue", "page.html"), CHECK, say("It is blue."), MET]
    ended = await chat.send("Make the header blue.", *blue)
    assert (ended.outcome, named(ended), left_before(ended)) == ("checked", [], left)
    await _again(chat, restart)
    form = [write("form", "page.html"), CHECK, say("The form is there."), MET]
    ended = await chat.send(message, *form)
    assert FORM in chat.asked()[-1]
    assert (ended.outcome, named(ended)) == ("checked", [])
    ended = await chat.send("Thanks!", say("You are welcome."))
    assert (chat.kinds(), named(ended)) == ([], [])


async def test_the_answer_to_the_question_is_work_on_what_is_missing(chat: Chat) -> None:
    """Asked about it, the agent does it: the comparison names it, so met settles it."""
    await _unclear(chat)
    form = [write("form", "page.html"), CHECK, say("The form is there."), MET]
    ended = await chat.send("Yes, please add it.", say("It has none."), *form)
    assert chat.kinds()[0] == "older_asked"
    assert FORM in chat.asked()[-1]
    assert (ended.outcome, named(ended)) == ("checked", [])


async def test_two_jobs_may_leave_something_missing(chat: Chat) -> None:
    await _unclear(chat)
    work = [write("map", "page.html"), CHECK, say("The place is on it.")]
    ended = await chat.send("Put a map on it.", *work, *_missing("the map"))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unclear", "the map")])
    assert left_before(ended) == [("unclear", FORM)]
    await chat.restart()
    await chat.send("continue", write("all", "page.html"), CHECK, say("Both are there."), MET)
    assert f"{FORM}; the map" in chat.asked()[-1]
