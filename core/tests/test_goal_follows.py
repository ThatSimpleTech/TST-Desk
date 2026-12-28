"""The goal belongs to its message, its branch and its job (TD-5524).

A first message was edited from a menu to a packing list, and the menu stayed
the goal. "Is the mail port open?" was answered in two calls, and since the goal
was asked for harder it took nine and ended as "Needs you".

Each test runs a chat through the real agent loop.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.chat_turns import Chat, call, listed, named, say, shell, write
from tests.test_ending_table import project
from tstd.app_goal import APP_CHECK, APP_QUALITY, APP_WROTE, app_goal
from tstd.attachments import DecodedAttachment, render_user_content
from tstd.autonomy.charter import Charter
from tstd.autonomy.runner import continue_prompt, first_prompt
from tstd.boundary_config import BoundarySection, CapsSection
from tstd.compaction_text import compose, summary_header
from tstd.mock import Script
from tstd.protocol import TaskListItem, TodoLoop, TurnAttachment, UserTurn, WorkGoal
from tstd.provider import ChatMessage, content_as_text
from tstd.session import Session
from tstd.task_list import carry_text, follow_branch
from tstd.todo_loop import FREE_CHANGES

__all__ = ["project"]
pytestmark = pytest.mark.goal_gate

MENU = "Write a menu for the pizzeria with six pizzas and their prices."
PACKING = "Write a packing list for a week of camping with two children."
PROGRAM = "Write the programme of the school concert, with the name of every piece."
ANOTHER = "Now write the invitation to the opening on the first of May."


def _own(request: str) -> dict[str, str]:
    return {"request": request, "quality": "It is all there.", "check": "Read it back."}


def _work(goal: str) -> list[Script]:
    """A model that writes its goal and one file, and stops when that is done."""
    item = "Write the file"
    return [
        listed((item, "in_progress"), goal=_own(goal)),
        *[write(goal), call("fs_read", path="notes.py"), listed((item, "done"))],
        *[say("It is written.")] * 4,
    ]


#: A model that writes no goal: two changes come back, then it is asked for the
#: goal alone and answers in words. Then it does the work.
STUBBORN = [write(), write(), say("I will write the file.")]


def _stubborn() -> list[Script]:
    return [*STUBBORN, write("page"), *[say("It is written.")] * 4]


def _next_job() -> list[Script]:
    """The same model in a chat that has had a goal: its first changes run without one."""
    return [*[write(f"draft {n}") for n in range(FREE_CHANGES)], *_stubborn()]


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    yield chat
    await chat.close()


# ── An edit and a change of branch ───────────────────────────────────────


@pytest.mark.parametrize("model", ["its own goal", "the app's goal"])
async def test_an_edited_message_is_not_held_to_the_old_goal(chat: Chat, model: str) -> None:
    own = model == "its own goal"
    await chat.send(MENU, *(_work("A menu") if own else _stubborn()))
    assert chat.goal() == ("A menu" if own else MENU)
    await chat.edit(0, PACKING, write("list"), say("Which things do you own already?"))
    # No goal of the new message was written.
    assert chat.goal() is None
    assert "pizz" not in "".join(content_as_text(m.content) for m in chat.mock.calls[0].messages)
    await chat.edit(0, PACKING, *_next_job())
    assert chat.goal() == PACKING


async def test_the_edited_message_gets_the_goal_its_model_writes(chat: Chat) -> None:
    await chat.send(MENU, *_work("A menu"))
    await chat.edit(0, PACKING, *_work("A packing list"))
    assert chat.goal() == "A packing list"
    # Set, not changed: this version of the chat had none before.
    events = chat.session.event_log.all_events
    kinds = [e.kind for e in events if isinstance(e, TodoLoop) and e.goal is not None]
    assert kinds == ["goal_set", "goal_set"]


async def test_the_goal_comes_back_with_its_branch(chat: Chat) -> None:
    await chat.send(MENU, *_work("A menu"))
    await chat.edit(0, PACKING, *_work("A packing list"))
    await chat.branch(0, 0)
    assert chat.goal() == "A menu"
    await chat.branch(0, 1)
    assert chat.goal() == "A packing list"


async def test_a_goal_set_before_the_edited_message_stays(chat: Chat) -> None:
    await chat.send(MENU, *_work("A menu"))
    await chat.send(ANOTHER, *_work("An invitation"))
    await chat.edit(1, PROGRAM, say("Which pieces are played?"))
    assert chat.goal() == "A menu"


@pytest.mark.parametrize("model", ["its own goal", "the app's goal"])
async def test_the_goal_comes_back_when_the_log_no_longer_has_it(chat: Chat, model: str) -> None:
    own = model == "its own goal"
    await chat.send(MENU, *(_work("A menu") if own else _stubborn()))
    await chat.edit(0, PACKING, *_work("A packing list"))
    log = chat.session.event_log
    log.replace([e for e in log.all_events if getattr(e, "goal", None) is None])
    await chat.branch(0, 0)
    assert chat.goal() == ("A menu" if own else MENU)


@pytest.mark.parametrize("items", [[], [TaskListItem(content="Goal: a, b", status="pending")]])
@pytest.mark.parametrize("carried", [True, False])
async def test_a_summary_brings_its_goal_back(
    tmp_path: Path, items: list[TaskListItem], carried: bool
) -> None:
    """The log may be too long to hold the goal; the summary says it in words."""
    goal = WorkGoal(**_own("A menu. Checked by: the cook"))
    core = "\n".join([*summary_header(3), "Goal: all of it, in short."])
    summary = compose(core, carry_text(items, goal if carried else None), "Files read: a.txt")
    session = Session(str(tmp_path))
    session.conversation[:] = [
        ChatMessage(role="system", content=summary),
        ChatMessage(role="user", content="ok"),
    ]
    session.work_goal = WorkGoal(**_own("A packing list"))
    await follow_branch(session, session._emit_reset(0, "ok"))
    assert session.work_goal == (goal if carried else None)


async def test_a_message_that_quotes_the_apps_note_sets_no_goal(tmp_path: Path) -> None:
    note = APP_WROTE.format(goal=WorkGoal(request=MENU, quality=APP_QUALITY, check=APP_CHECK))
    session = Session(str(tmp_path))
    session.conversation[:] = [
        ChatMessage(role="user", content=f"What does this mean? {note}"),
        ChatMessage(role="assistant", content=f"The app wrote this: {note}"),
    ]
    session.work_goal = WorkGoal(**_own("A packing list"))
    await follow_branch(session, session._emit_reset(0, "ok"))
    assert session.work_goal is None


async def test_the_goal_of_a_branch_survives_a_restart(chat: Chat) -> None:
    await chat.send(MENU, *_work("A menu"))
    await chat.edit(0, PACKING, say("How many days will you be away?"))
    await chat.restart()
    assert chat.goal() is None


# ── The next message ─────────────────────────────────────────────────────


async def test_the_apps_goal_lasts_for_its_job(chat: Chat) -> None:
    await chat.send(MENU, *_stubborn())
    assert chat.goal() == MENU
    await chat.send(ANOTHER, *_next_job())
    # The next job is asked for its own goal, and gets its own words.
    assert chat.goals() == [(MENU, True), (ANOTHER, True)]
    assert chat.goal() == ANOTHER


async def test_the_next_job_is_asked_for_its_own_goal(chat: Chat) -> None:
    await chat.send(MENU, *_stubborn())
    await chat.send(ANOTHER, *_work("An invitation"))
    assert chat.goals() == [(MENU, True), ("An invitation", False)]


@pytest.mark.parametrize(
    ("message", "goal"),
    [("continue", MENU), ("Siga", MENU), ("Está bien", f"{MENU} Está bien")],
    ids=["go-on", "sigue", "few-words"],
)
async def test_a_go_ahead_after_the_apps_goal_still_says_what_was_asked(
    chat: Chat, message: str, goal: str
) -> None:
    """ "continue" goes on with that goal. Other words follow it when they are too few
    to say what to do."""
    await chat.send(MENU, *_stubborn())
    await chat.send(message, *_next_job())
    assert chat.goal() == goal


async def test_a_goal_the_model_wrote_stays_over_the_next_message(chat: Chat) -> None:
    await chat.send(MENU, *_work("A menu"))
    ended = await chat.send("Make the prices bigger, please.", write("big"), say("They are."))
    assert chat.goal() == "A menu"
    assert not ended.needs


async def test_the_apps_goal_is_over_after_a_restart_too(chat: Chat) -> None:
    await chat.send(MENU, *_stubborn())
    await chat.restart()
    await chat.send(ANOTHER, *_next_job())
    assert chat.goal() == ANOTHER


# ── The app's words ──────────────────────────────────────────────────────

GO_AHEADS = ["Está bien", "Siga", "Keep working", "No, stop", "Send it"]


@pytest.mark.parametrize("message", GO_AHEADS)
async def test_a_short_message_never_stands_alone(chat: Chat, message: str) -> None:
    await chat.send(MENU, say("Shall I start?"))
    await chat.send(message, *_stubborn())
    assert chat.goal() == f"{MENU} {message}"


async def test_a_question_in_passing_does_not_become_the_job(chat: Chat) -> None:
    await chat.send(MENU, say("Shall I start with the prices?"))
    await chat.send("What is the tax on food in this country?", say("It is ten percent."))
    await chat.send("Go ahead", *_stubborn())
    assert chat.goal() == f"{MENU} What is the tax on food in this country? Go ahead"


async def test_a_job_that_ended_is_not_quoted_again(chat: Chat) -> None:
    await chat.send(MENU, *_stubborn())
    thanks = "Thank you, that is just what I wanted."
    await chat.send(thanks, say("Good."))
    await chat.send(ANOTHER, *_next_job())
    assert chat.goal() == f"{thanks} {ANOTHER}"


async def test_a_file_sent_along_is_quoted_by_its_name(chat: Chat) -> None:
    folded = "--- attached file: prices.txt (12 bytes) ---\nMargherita 9"
    file = TurnAttachment(name="prices.txt", size=12)
    await chat.send(f"{MENU}\n\n{folded}", *_stubborn(), typed=MENU, attachments=[file])
    assert chat.goal() == f"{MENU} (prices.txt)"


async def test_a_message_that_is_only_a_file_is_quoted_by_its_name(chat: Chat) -> None:
    await chat.send(MENU, say("Send me the prices."))
    folded = "--- attached file: prices.txt (12 bytes) ---\nMargherita 9"
    file = TurnAttachment(name="prices.txt", size=12)
    await chat.send(folded, *_stubborn(), typed="", attachments=[file])
    assert chat.goal() == f"{MENU} prices.txt"


async def test_a_picture_and_a_file_are_quoted_once(chat: Chat) -> None:
    """The message lists the files first, the log lists them as they were sent."""
    sent = [
        DecodedAttachment(name="oven.png", size=9, mime="image/png"),
        DecodedAttachment(name="prices.txt", size=12, text="Margherita 9"),
    ]
    files = [TurnAttachment(name=item.name, size=item.size) for item in sent]
    shown = render_user_content(MENU, sent)
    await chat.send(shown, *_stubborn(), typed=MENU, attachments=files)
    assert chat.goal() == f"{MENU} (oven.png, prices.txt)"


async def test_what_the_app_sent_in_an_unattended_run_is_not_quoted(chat: Chat) -> None:
    """A person writes on in the chat of a run; what it was for is theirs, too."""
    wall, caps = BoundarySection(), CapsSection()
    done = ["Six pizzas", "A price for each"]
    charter = Charter(objective=MENU, definition_of_done=done, boundary=wall, caps=caps)
    await chat.send(first_prompt(charter), say("Six are done."))
    await chat.send(continue_prompt(charter, 1), say("All are done."))
    await chat.send(ANOTHER, *_next_job())
    assert chat.goal() == f"{MENU} {ANOTHER}"


def _drop_first_turn(chat: Chat) -> None:
    """What a long chat does to its log: the oldest events go."""
    log = chat.session.event_log
    second = [e for e in log.all_events if isinstance(e, UserTurn)][1]
    log.replace([e for e in log.all_events if e.seq >= second.seq])


async def test_words_still_in_a_cut_log_are_quoted_once(chat: Chat) -> None:
    await chat.send("Pizza menu", say("How many?"))
    await chat.send("Six, please", *_stubborn())
    assert chat.goal() == "Pizza menu. Six, please"
    _drop_first_turn(chat)
    await chat.send("ok", *_next_job())
    assert chat.goal() == "Pizza menu. Six, please. ok"


async def test_a_word_that_only_ends_like_the_message_stays_whole(chat: Chat) -> None:
    await chat.send("Write a", say("A what?"))
    await chat.send("cookbook", *_stubborn())
    _drop_first_turn(chat)
    log = chat.session.event_log
    log.replace([e for e in log.all_events if not isinstance(e, UserTurn)])
    await chat.send("ok", *_next_job())
    assert chat.goal() == "Write a. cookbook. ok"


async def test_a_later_message_that_begins_the_same_does_not_hide_the_first() -> None:
    later = UserTurn(session_id="s", turn_id="t", content=f"{MENU} In blue.", seq=900)
    goal = app_goal(MENU, [], [later])
    assert goal is not None
    assert goal.request == f"{MENU} {MENU} In blue."


async def test_a_pasted_log_does_not_push_the_request_out(chat: Chat) -> None:
    log = "\n".join(f"line {n}: could not open the socket" for n in range(60))
    await chat.send(f"Find out why the server stops at night.\n{log}\nWrite it down.", *_stubborn())
    goal = str(chat.goal())
    assert goal.startswith("Find out why the server stops at night. line 0")
    assert goal.endswith("could not open the socket Write it down.")
    assert " … " in goal
    assert len(goal) <= 600


# ── Announced once ───────────────────────────────────────────────────────

EMPTY = listed()
NO_GOAL_IN_IT = listed(("Write the menu", "in_progress"))
HALF = listed(("Write the menu", "in_progress"), goal={"request": "", "quality": "", "check": ""})


@pytest.mark.parametrize(
    "answer",
    [EMPTY, NO_GOAL_IN_IT, HALF, say("I will."), write("tried"), listed(goal=_own("A menu"))],
    ids=["empty list", "no goal", "half a goal", "words", "the write again", "empty with a goal"],
)
async def test_the_apps_goal_is_announced_once(chat: Chat, answer: Script) -> None:
    done = listed(("Write the menu", "done"))
    work = [write(), write(), answer, write("page"), done, *[say("It is written.")] * 4]
    await chat.send(MENU, *work)
    assert chat.goals() == [(MENU, True)]
    assert chat.goal() == MENU
    assert (chat.root / "notes.py").read_text(encoding="utf-8") in ("page", "tried")


async def test_a_write_beside_an_empty_list_runs_and_keeps_the_goal(chat: Chat) -> None:
    both = Script(kind="tool_call", tool_batch=(_pair(EMPTY), _pair(write("both"))))
    await chat.send(MENU, write(), write(), both, *[say("It is written.")] * 4)
    assert chat.goals() == [(MENU, True)]
    assert chat.goal() == MENU
    assert (chat.root / "notes.py").read_text(encoding="utf-8") == "both"


def _pair(script: Script) -> tuple[str, str]:
    return script.tool_name, script.tool_arguments


# ── A reply in words ─────────────────────────────────────────────────────

LOOK = shell("python3 -c \"import sys; sys.exit('nothing answers')\"")
ANSWER = "No, nothing answers on the mail port."


async def test_an_answer_after_a_command_that_came_back_is_the_end(chat: Chat) -> None:
    """Asked about the command once; the same answer again ends it."""
    after = [listed(("Try the port", "done"), goal=_own("Say if it is open")), LOOK, say(ANSWER)]
    answers = [say(ANSWER)] * 2
    ended = await chat.send("Is the mail port open on this computer?", LOOK, *answers, *after)
    assert len(chat.mock.calls) == 3
    assert (ended.outcome, named(ended), chat.goal()) == (None, [], None)


async def test_a_command_that_came_back_twice_may_still_be_answered(chat: Chat) -> None:
    ended = await chat.send("Is the mail port open here?", LOOK, LOOK, say(ANSWER), say(ANSWER))
    assert len(chat.mock.calls) == 4
    assert (ended.outcome, chat.goal()) == (None, None)


QUESTIONS = [
    "Which colour do you want for the header, red or blue?",
    "I can do that. Which colour do you want: **red or blue?**",
    "¿De qué color lo quieres, rojo o azul? 🙂",
]


@pytest.mark.parametrize("question", QUESTIONS)
async def test_a_question_to_the_person_is_the_end(chat: Chat, question: str) -> None:
    ended = await chat.send(MENU, write(), say(question), *[say(question)] * 4)
    assert len(chat.mock.calls) == 2
    assert (ended.outcome, chat.goal()) == (None, None)
    # The answer is read at once.
    await chat.send("Blue, please.", *_stubborn())
    assert chat.goal() == f"{MENU} Blue, please."


async def test_a_question_to_the_request_for_the_goal_alone_is_the_end(chat: Chat) -> None:
    ended = await chat.send(MENU, write(), write(), say(QUESTIONS[0]), *[say("Again.")] * 4)
    assert len(chat.mock.calls) == 3
    assert (ended.outcome, chat.goal()) == (None, None)


@pytest.mark.parametrize("words", ["I will write it now.", "It is done.", "Ready? Then I go on."])
async def test_words_that_claim_to_go_on_are_asked_for_the_goal(chat: Chat, words: str) -> None:
    await chat.send(MENU, write(), say(words), say(words), write("page"), *[say("Done.")] * 4)
    assert chat.goals() == [(MENU, True)]
    assert (chat.root / "notes.py").read_text(encoding="utf-8") == "page"


# ── The provider refuses the request for the goal alone ──────────────────


def _refuses(status: int, code: str = "bad_request") -> Script:
    text = "attempted to call tool fs_write which was not in request.tools"
    return Script(kind="error", error_code=code, status_code=status, content=text)


@pytest.mark.parametrize("status", [400, 422])
async def test_a_refused_request_for_the_goal_brought_none(chat: Chat, status: int) -> None:
    work = [write(), write(), _refuses(status), write("page"), *[say("It is written.")] * 4]
    ended = await chat.send(MENU, *work)
    assert not ended.failed
    assert chat.goals() == [(MENU, True)]
    assert (chat.root / "notes.py").read_text(encoding="utf-8") == "page"


async def test_a_refused_request_when_no_message_says_what_to_do(chat: Chat) -> None:
    ended = await chat.send("ok", write(), write(), _refuses(400), say("Never asked for."))
    assert (ended.failed, ended.outcome) == (False, "needs_you")
    assert [kind for kind, _ in named(ended)] == ["goal"]


async def test_a_refusal_of_any_other_request_still_fails_the_turn(chat: Chat) -> None:
    ended = await chat.send(MENU, write(), _refuses(400), say("Never asked for."))
    assert ended.failed


async def test_a_wrong_key_still_fails_the_turn(chat: Chat) -> None:
    ended = await chat.send(MENU, write(), write(), _refuses(401, "auth_failed"), say("Never."))
    assert ended.failed
    assert chat.goal() is None
    assert sum(isinstance(e, UserTurn) for e in chat.session.event_log.all_events) == 1
