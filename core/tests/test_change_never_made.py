"""A change that came back unrun and was never made: "Goal: met" does not end it in silence.

What the files hold decides whether it was made, not what a command says.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import GOAL, Chat, listed, named, say, shell, write
from tests.test_shell_tools import _python
from tstd.goal_end import MET_BUT_NOT_DONE

pytestmark = [
    pytest.mark.goal_gate,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines"),
]

PAGE = write("<h1>Hi</h1>", "page.html")
BUILT = say("I built the page.")
MET = say("Goal: met")
YES = say("yes, it is built.")
CHECK = shell(_python("import sys; sys.exit(0)"))
STARTED, DONE = (listed(("Build the page", s), goal=GOAL) for s in ("in_progress", "done"))
NEVER = "came back unrun and was not made"
restarts = pytest.mark.parametrize("restart", [False, True], ids=["", "after a restart"])


@pytest.fixture
async def chat(tmp_path: Path) -> AsyncIterator[Chat]:
    chat = Chat(tmp_path)
    yield chat
    await chat.close()


def _asked(chat: Chat) -> int:
    """How often the turn was told that the change was never made."""
    return sum(NEVER in note for note in chat.asked())


async def _claimed(chat: Chat) -> None:
    ended = await chat.send("Build page.html.", PAGE, BUILT)
    assert ended.outcome == "unchecked" and named(ended) == [("left", "page.html")]


async def test_the_claim_is_answered_once_and_the_ending_names_the_change(chat: Chat) -> None:
    ended = await chat.send("Build page.html.", PAGE, BUILT)
    assert _asked(chat) == 1 and "page.html" in chat.asked()[-1]
    assert chat.asked()[-1].endswith("\nGoal: met")
    assert ended.outcome == "unchecked" and named(ended) == [("left", "page.html")]
    assert ended.needs[0].reason == "This change came back unrun and was never made"


async def test_the_change_made_after_the_question_is_all_it_wants(chat: Chat) -> None:
    script = [PAGE, BUILT, MET, MET]
    ended = await chat.send("Build page.html.", *script, PAGE, CHECK, say("It is there now."))
    assert (chat.root / "page.html").exists()
    assert ended.outcome == "checked" and named(ended) == []


@pytest.mark.parametrize(
    "made",
    [
        PAGE,
        write("body {}", "style.css"),
        shell("cp draft.html page.html"),
        shell(f"{sys.executable} make.py"),
    ],
    ids=["the change itself", "another file", "a command", "a script that does not say it"],
)
async def test_a_change_made_after_it_came_back_is_not_asked_about(chat: Chat, made: Any) -> None:
    (chat.root / "draft.html").write_text("<h1>Hi</h1>")
    (chat.root / "make.py").write_text("open('page.html', 'w').write('<h1>Hi</h1>')")
    ended = await chat.send("Build page.html.", PAGE, STARTED, made, DONE, YES, CHECK, BUILT)
    assert _asked(chat) == 0 and named(ended) == []


async def test_a_command_that_leaves_the_files_as_they_were_makes_no_change(chat: Chat) -> None:
    copies = shell("test -d no && cp draft.html page.html; true")
    ended = await chat.send("Build page.html.", PAGE, STARTED, copies, DONE, YES, CHECK, BUILT)
    assert _asked(chat) == 1
    assert ended.outcome == "unchecked" and ("left", "page.html") in named(ended)


async def test_a_command_that_came_back_is_named_by_its_files(chat: Chat) -> None:
    ended = await chat.send("Build page.html.", shell("echo hi > page.html"), BUILT)
    assert _asked(chat) == 1 and named(ended) == [("left", "page.html")]


async def test_it_is_asked_with_a_list_too(chat: Chat) -> None:
    ended = await chat.send("Build page.html.", PAGE, STARTED, DONE, YES, CHECK, BUILT)
    assert _asked(chat) == 1
    assert ended.outcome == "unchecked" and ("left", "page.html") in named(ended)


async def test_an_end_without_a_clear_answer_names_it_too(chat: Chat) -> None:
    ended = await chat.send("Build page.html.", PAGE, *[say(f"Look {n}.") for n in range(9)])
    assert _asked(chat) == 0 and ended.outcome == "unchecked"
    assert ("left", "page.html") in named(ended)


@restarts
async def test_continue_is_held_to_it(chat: Chat, restart: bool) -> None:
    await _claimed(chat)
    if restart:
        await chat.restart()
    ended = await chat.send("continue", BUILT)
    assert "page.html" in chat.asked()[0] and _asked(chat) == 0  # the comparison names it
    assert ended.outcome == "unchecked" and named(ended) == [("left", "page.html")]
    ended = await chat.send("continue", PAGE, CHECK, say("It is there now."))
    assert ended.outcome == "checked" and named(ended) == []


@restarts
async def test_continue_finds_the_file_there(chat: Chat, restart: bool) -> None:
    """Somebody else made it: the files say so."""
    await _claimed(chat)
    if restart:
        await chat.restart()
    (chat.root / "page.html").write_text("<h1>Hi</h1>")
    ended = await chat.send("continue", say("The page is there."))
    assert named(ended) == []


@restarts
async def test_another_message_leaves_it_named(chat: Chat, restart: bool) -> None:
    await _claimed(chat)
    if restart:
        await chat.restart()
    ended = await chat.send("Thanks!", say("You are welcome."), say("Not asked for"))
    assert ended.outcome is None and [need.kind for need in ended.before] == ["unclear"]
    assert ended.needs == [] and "page.html" in ended.before[0].text


@restarts
async def test_a_script_makes_it_after_continue(chat: Chat, restart: bool) -> None:
    await _claimed(chat)
    if restart:
        await chat.restart()
    (chat.root / "make.py").write_text("open('page.html', 'w').write('<h1>Hi</h1>')")
    script = shell(f"{sys.executable} make.py")
    ended = await chat.send("continue", script, CHECK, say("It is there now."))
    assert ended.outcome == "checked" and named(ended) == []


async def test_met_beside_words_that_say_what_is_not_built_is_not_checked(chat: Chat) -> None:
    """The check passed, and the reply says itself that a part is not there (TD-5580)."""
    said = "The page is there. The export is not implemented yet. The next step is to add it."
    script = [STARTED, PAGE, CHECK, DONE, YES, BUILT, CHECK, *[say(f"{said}\nGoal: met")] * 3]
    ended = await chat.send("Build the page with an export.", *script)
    lacks = "The export is not implemented yet"
    assert (ended.outcome, named(ended)) == ("unchecked", [("unclear", lacks)])
    # The agent is told once what does not fit, before the turn ends so.
    assert sum(MET_BUT_NOT_DONE.format(what=lacks) in note for note in chat.asked()) == 1
