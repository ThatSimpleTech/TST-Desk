"""How a job ends when its review rounds are used up, and who is told (TD-5521)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, Chat, call, listed, named, say, shell, write
from tests.shell_told import BOTH, told
from tests.test_ending_table import BUILD, TEST, project
from tstd.mock import Script
from tstd.protocol import TurnComplete
from tstd.turn_outcome import ending_of

__all__ = ["project", "told"]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

EMPTIED = call("task_list", tasks=[])
STEP = "Fix the total"


def _fails(project: Path, check: str = "test") -> None:
    (project / f"{check}.code").write_text("1", encoding="utf-8")


def _done(*more: tuple[str, str] | tuple[str, str, str]) -> Script:
    return listed((STEP, "done"), *more, goal=GOAL)


def _work(*more: Script) -> list[Script]:
    """The work and its first stop; what follows is the only round allowed."""
    return [
        listed((STEP, "in_progress"), goal=GOAL),
        write("one"),
        *more,
        _done(),
        say("Fixed."),
        write("two"),
    ]


async def _ends(project: Path, *script: Script, rounds: int = 1) -> TurnComplete:
    chat = Chat(project, review_rounds=rounds)
    ended = await chat.send("Fix the total.", *script)
    await chat.close()
    return ended


# ── Failed checks come first ─────────────────────────────────────────────


async def test_failed_checks_are_named_before_what_was_left_undone(project: Path) -> None:
    _fails(project)
    steps = [
        ("Publish it", "blocked", "No login"),
        ("Ask the bank", "blocked", "No login"),
        ("Update the page", "pending"),
        ("Write the notes", "pending"),
        ("Tell the team", "pending"),
    ]
    ended = await _ends(
        project, *_work(), shell(TEST), shell(BUILD), _done(*steps), say("a"), say("b"), say("c")
    )
    assert ended.outcome == "needs_you"
    assert len(named(ended)) == 6
    line = ending_of(ended)
    assert line is not None
    assert line.startswith("Needs you: has not passed: npm test (exited with code 1); blocked: ")
    assert line.endswith("; and 1 more")


@pytest.mark.parametrize("told", BOTH, indirect=True)
async def test_a_check_without_a_result_stays_behind_the_steps(project: Path, told: bool) -> None:
    if told:  # what `head` stops may have failed only for that
        _fails(project)
    hidden = f"{TEST} | head -1" if told else f"{TEST} | tail -3"
    ended = await _ends(
        project,
        *_work(),
        shell(hidden),
        shell(BUILD),
        _done(("Publish it", "blocked", "No login")),
        say("a"),
        say("b"),
    )
    line = ending_of(ended)
    assert line is not None
    assert line.startswith("Needs you: blocked: Publish it (No login); has not passed: npm test |")


# ── The list emptied in the last round ───────────────────────────────────


@pytest.mark.parametrize("emptied", [False, True])
async def test_a_failed_test_needs_the_person_with_the_list_emptied(
    project: Path, emptied: bool
) -> None:
    _fails(project)
    last = [EMPTIED] if emptied else []
    ended = await _ends(project, *_work(), shell(TEST), shell(BUILD), *last, say("a"), say("b"))
    assert (ended.outcome, named(ended)) == ("needs_you", [("unsettled", TEST)])


async def test_an_emptied_list_with_everything_passed_is_as_before(project: Path) -> None:
    ended = await _ends(project, *_work(), shell(TEST), EMPTIED, say("a"), say("b"))
    assert (ended.outcome, named(ended)) == ("checked", [])


async def test_an_emptied_list_before_the_last_round_is_as_before(project: Path) -> None:
    _fails(project)
    ended = await _ends(
        project, *_work(), shell(TEST), shell(BUILD), EMPTIED, say("a"), say("b"), rounds=3
    )
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", TEST)])


# ── A command that is not plainly a check ────────────────────────────────

LOOKED = "node nothere.js"


async def test_a_command_that_is_no_plain_check_does_not_need_the_person(project: Path) -> None:
    _fails(project, "nothere.js")
    ended = await _ends(project, *_work(shell(LOOKED), shell(TEST)), shell(TEST), say("Fixed."))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", LOOKED)])


async def test_it_does_with_nothing_passed_after_it(project: Path) -> None:
    _fails(project, "nothere.js")
    ended = await _ends(project, *_work(shell(TEST)), shell(TEST), shell(LOOKED), say("Fixed."))
    assert (ended.outcome, named(ended)) == ("needs_you", [("check", LOOKED)])


async def test_it_is_named_beside_a_plain_check_that_failed(project: Path) -> None:
    _fails(project, "nothere.js")
    _fails(project)
    ended = await _ends(
        project, *_work(shell(LOOKED), shell(TEST)), shell(BUILD), say("Fixed."), say("Fixed.")
    )
    assert ended.outcome == "needs_you"
    assert named(ended) == [("unsettled", LOOKED), ("unsettled", TEST)]


async def test_the_next_job_reads_a_plain_check_from_the_last_ending(project: Path) -> None:
    """The check an ending named is as plain in the turn after it."""
    _fails(project)
    chat = Chat(project, review_rounds=1)
    await chat.send("Fix the total.", *_work(), shell(TEST), shell(BUILD), say("Fixed."))
    ended = await chat.send(
        "continue", write("three"), _done(), say("Fixed."), write("four"), shell(BUILD), say("Ok.")
    )
    await chat.close()
    assert (ended.outcome, named(ended)) == ("needs_you", [("unsettled", TEST)])
