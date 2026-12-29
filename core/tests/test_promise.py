"""A turn that only promises is asked once: do it now, or say that there is nothing to do.

The words decide only whether to ask. A promise they miss ends the turn as before, and a
reply they take for one costs a short call: "Nothing to do now" goes with the question.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import left_before
from tests.test_goal_end import MET, OPEN, _asked, _done, _items, _needs, _run, _write
from tests.test_todo_loop import _brain, _call, _kinds, _list, _quick, _say
from tstd.goal_end import nothing_to_do, promise_question
from tstd.mock import Script
from tstd.promise import says_next
from tstd.protocol import AssistantRetract, TaskListItem
from tstd.provider import content_as_text
from tstd.session import Session
from tstd.todo_loop import TurnTodoLoop

PROMISE = "Good idea. I'll build it now."
ASKED = "You ended the turn by saying what you will do next"
DONE = [TaskListItem(content="Header", status="done")]


def _withdrawn(session: Session) -> list[str]:
    log = session.event_log.all_events
    return [e.reason for e in log if isinstance(e, AssistantRetract)]


# ── Asked once ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("message", "seed"),
    [("Build page.html.", []), ("Continue.", []), ("Continue.", DONE)],
    ids=["the first message", "continue with nothing", "continue after a finished list"],
)
async def test_an_agent_that_only_promised_does_it(
    tmp_path: Path, message: str, seed: list[TaskListItem]
) -> None:
    script = [_say(PROMISE), _write(), _say("It is there."), _say("Goal: met")]
    session, mock = await _run(tmp_path, script, message, seed=seed)
    ended = await _done(session)
    assert (tmp_path / "page.html").exists()
    assert _kinds(session)[0] == "promise_asked" and _kinds(session)[-1] == "compared"
    assert ended.outcome == "unchecked"
    assert len(_brain(mock)) == len(script)
    asked = content_as_text(_brain(mock)[1].messages[-1].content)
    assert ASKED in asked and asked.endswith("reply with only this line:\nNothing to do now")


def test_the_question_names_what_it_depends_on() -> None:
    """An agent that was asked how it would do it, or not to change anything, does not."""
    asked = promise_question()
    assert "If the user's message asks for that work, do it now" in asked
    assert (
        "If it asked only for an answer, an explanation or a plan, or said not to change "
        "anything, reply with only this line:" in asked
    )


async def test_a_promise_after_a_look_is_asked_for_too(tmp_path: Path) -> None:
    """However much the turn read: nothing changed in it."""
    look = _call("fs_list", path=".")
    script = [look, _say(PROMISE), _write(), _say("It is there."), _say("Goal: met")]
    session, mock = await _run(tmp_path, script, "Build it.")
    await _done(session)
    assert _kinds(session) == ["promise_asked", "list_asked", "compared"]
    assert (tmp_path / "page.html").exists()
    assert len(_brain(mock)) == len(script)


@pytest.mark.parametrize("answer", ["Nothing to do now", "**Nothing to do now.**"])
async def test_an_agent_with_nothing_to_do_says_so_and_nobody_sees_it(
    tmp_path: Path, answer: str
) -> None:
    said = "Ports are numbers. Let me start with the low ones."
    session, mock = await _run(tmp_path, [_say(said), _say(answer)], "What is a port?")
    ended = await _done(session)
    assert (ended.outcome, ended.needs) == (None, [])
    assert _withdrawn(session) == ["nothing_to_do"]
    assert content_as_text(session.conversation[-1].content) == said
    assert _asked(session, ASKED) == 0
    assert len(_brain(mock)) == 2


async def test_an_answer_that_took_many_looks_ends_with_that_line(tmp_path: Path) -> None:
    """It changed nothing and nothing was to be done, so there is nothing to compare."""
    looks = [_call("fs_list", path=".")] * 3
    script = [*looks, _say("I'll make the header blue."), _say("Nothing to do now")]
    session, mock = await _run(tmp_path, script, "How will you fix it? Do not change anything.")
    ended = await _done(session)
    assert (ended.outcome, ended.needs) == (None, [])
    assert _kinds(session) == ["promise_asked"]
    assert content_as_text(session.conversation[-1].content) == "I'll make the header blue."
    assert len(_brain(mock)) == len(script)


async def test_it_is_asked_once_a_turn(tmp_path: Path) -> None:
    """Also when the first time was before the turn had its list."""
    script = [_say(PROMISE), _list(("Page", "pending")), _say(PROMISE), _say("I will do it now.")]
    session, _ = await _run(tmp_path, script, "Build it.")
    ended = await _done(session)
    assert _kinds(session) == ["promise_asked", "sent_back"]
    assert (ended.outcome, _needs(ended)) == ("needs_you", [("open", "Page")])


async def test_a_second_promise_ends_the_turn(tmp_path: Path) -> None:
    session, mock = await _run(tmp_path, [_say(PROMISE)] * 5, "Build page.html.")
    ended = await _done(session)
    assert _kinds(session) == ["promise_asked"]
    assert (ended.outcome, ended.needs) == (None, [])
    assert len(_brain(mock)) == 2


async def test_a_promise_for_something_new_beside_an_open_step(tmp_path: Path) -> None:
    """The open step is asked about first. It is not wanted, and the promise still counts."""
    switch = _write("switch.html")
    script = [_say("I'll add the switch now."), _say("Not asked for"), switch, _say("Added.")]
    session, mock = await _run(
        tmp_path, [*script, _say("Goal: met")], "Add a dark mode switch.", seed=OPEN
    )
    ended = await _done(session)
    assert (tmp_path / "switch.html").exists() and not (tmp_path / "test.html").exists()
    assert _kinds(session)[:2] == ["older_asked", "promise_asked"]
    assert _items(session) == [(item.content, item.status) for item in OPEN]
    assert ("open", "Write test.html") in left_before(ended)
    assert len(_brain(mock)) == 5


async def test_a_promise_after_the_question_about_older_work_is_asked_for_once(
    tmp_path: Path,
) -> None:
    session, mock = await _run(tmp_path, [_say(PROMISE)] * 5, "Yes, build it", seed=OPEN)
    ended = await _done(session)
    assert _kinds(session) == ["older_asked", "promise_asked"]
    assert (_needs(ended), left_before(ended)) == ([], [("open", "Write test.html")])
    assert len(_brain(mock)) == 3


@pytest.mark.parametrize(
    "said", ["Okay, moving on to page.html.", "Vale, sigo con page.html.", "Paso a page.html."]
)
async def test_moving_on_to_the_work_is_a_promise_without_a_call(tmp_path: Path, said: str) -> None:
    """Only the agent says that of itself."""
    script = [_say(said), _write(), _say("It is there."), _say("Goal: met")]
    session, _ = await _run(tmp_path, script, "Build page.html.")
    await _done(session)
    assert _kinds(session)[0] == "promise_asked"
    assert (tmp_path / "page.html").exists()


@pytest.mark.parametrize("looked", [False, True], ids=["an answer", "after a call"])
async def test_what_comes_next_is_a_promise_only_in_a_turn_that_worked(
    tmp_path: Path, looked: bool
) -> None:
    """Nobody is named who does it: "The mobile app is next" also answers a question."""
    said = _say("Dark mode shipped in May. The mobile app is next.")
    looks = [_call("fs_list", path=".")] if looked else []
    script = [*looks, said, *([_say("Nothing to do now")] if looked else [])]
    session, mock = await _run(tmp_path, script, "What does the roadmap say?")
    await _done(session)
    assert _kinds(session) == (["promise_asked"] if looked else [])
    assert len(_brain(mock)) == len(script)


async def test_a_scheduled_run_is_asked_too(tmp_path: Path) -> None:
    script = [_say(PROMISE), _write(), _say("It is there."), *[_say("Goal: met")] * 2]
    session, _ = await _run(tmp_path, script, "Build page.html.", scheduled=True)
    await _done(session)
    assert (tmp_path / "page.html").exists()


# ── Not asked ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("script", "settings"),
    [
        ([_say("I'll build it now. Which colour do you want?")], {}),
        ([_say(PROMISE)], {"plan": True}),
        ([_say(PROMISE)], {"enforcement": "off"}),
        ([_say(PROMISE)], {"enforcement": "remind"}),
        ([_say(PROMISE)], {"review": "basic"}),
    ],
    ids=["a question", "plan mode", "off", "remind", "basic"],
)
async def test_the_turn_just_ends(
    tmp_path: Path, script: list[Script], settings: dict[str, Any]
) -> None:
    session, mock = await _run(tmp_path, [*script, *[_say("Done.")] * 3], "Build it.", **settings)
    await _done(session)
    assert "promise_asked" not in _kinds(session)
    assert len(_brain(mock)) == len(script)


async def test_a_list_with_open_steps_keeps_its_own_note(tmp_path: Path) -> None:
    """Work from a list is sent back to its next step, as before."""
    script = [_list(("Page", "pending")), _say(PROMISE), _write(), _quick(0)]
    script += [_list(("Page", "done")), _say("There."), _quick(0), _say(MET)]
    session, _ = await _run(tmp_path, script)
    await _done(session)
    assert _kinds(session) == ["sent_back", "review_started", "review_clean"]


async def test_a_helper_is_not_asked(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    session.delegate_depth = 1
    messages = session.conversation
    assert await TurnTodoLoop(session, message="Build it.").at_turn_end(messages) == "end"


def test_a_restart_does_not_ask_again(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    loop = TurnTodoLoop(session, message="Build it.")
    loop.promise_asked = True
    assert TurnTodoLoop(session, place=loop.place()).promise_asked


# ── The words ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "reply",
    [
        "I'll build it now.",
        "I\u2019ll build it now.",
        "Sure! I will start with the header.",
        "**I'll fix that right away.**",
        "Let me start with the header",
        "Let me take a look at the file first...",
        "Good point. I'm going to add the switch.",
        "I am now starting with item 1.",
        "The plan:\n\n1. Header\n2. Footer\n\nI'll begin with the header.",
        "Next, I'll do these:\n- the header\n- the footer",
        "Here is what I'll do:\n1. Write the page.\n2. Open it.",
        "I'll get started. It will take a few minutes.",
        "Let's start with the header.",
        "On it!",
        "Starting now.",
        "Voy a crear la p\u00e1gina ahora.",
        "De acuerdo. Empezar\u00e9 con el encabezado.",
        "Lo har\u00e9 enseguida.",
        "Ahora mismo lo hago.",
        "D\u00e9jame empezar por el men\u00fa.",
        "Perfecto, empiezo con el pie de p\u00e1gina.",
        "Me pongo con ello.",
        "Manos a la obra.",
    ],
)
def test_it_says_what_comes_next(reply: str) -> None:
    assert says_next(reply)


@pytest.mark.parametrize(
    "reply",
    [
        "",
        "The title is red.",
        "I'll build it now. Which colour do you want?",
        "Shall I start now?",
        "\u00bfQuieres que empiece ahora?",
        "Voy a crear la p\u00e1gina. \u00bfDe qu\u00e9 color la quieres?",
        "That is all. Let me know if you want more.",
        "I'll wait for your answer.",
        "I'll be here if you need me.",
        "Once you approve, I'll start.",
        "If you want, I'll add it.",
        "Tell me the colour and I'll add it.",
        "Send me the file and I will read it.",
        "I'll keep that in mind.",
        "I will not touch the old files.",
        "I'll start with the header. The header is the part at the top of the page.",
        "I'll use this:\n\n```\nnpm test\n```",
        "Dime el color y lo har\u00e9.",
        "Si quieres, lo a\u00f1adir\u00e9.",
        "Cuando me lo confirmes, empezar\u00e9.",
        "Esperar\u00e9 tu respuesta.",
        "No voy a tocar los archivos.",
        "Av\u00edsame cuando est\u00e9 listo.",
        "El caf\u00e9 est\u00e1 listo.",
    ],
)
def test_it_does_not(reply: str) -> None:
    assert not says_next(reply)


def test_the_answer_is_that_line_alone() -> None:
    assert nothing_to_do("Nothing to do now") and nothing_to_do("> *Nothing to do now.*")
    assert not nothing_to_do("Nothing to do now, the page is built.")
    assert promise_question().endswith("\nNothing to do now")
    waits = promise_question(running=["job-1"])
    assert "call wait_for now" in waits and "Nothing runs after" not in waits
    assert waits.endswith("\nNothing to do now")
