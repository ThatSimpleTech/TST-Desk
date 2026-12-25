"""What the last ending named stays until it is settled (TD-5521).

Five rounds were used up with the tests failing, a step blocked and one open:
"Needs you", with all three named. The person wrote "continue", the model made
one edit and built, and the job was "Done and checked". Nothing had been settled.

Each test runs a chat of several turns through the real agent loop.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, Chat, listed, named, say, shell, write
from tests.test_ending_table import BUILD, LINT, PIPED, TEST, project
from tstd.mock import Script
from tstd.protocol import TodoLoop

__all__ = ["project"]
PAGE = "Build the shop page with the prices of all our cakes."
GO_AHEADS = ["continue", "Sí, sigue", "fix the tests"]
NEXT_JOB = "Now write the delivery page, with a map and the hours."


def _items(first: str, *left: tuple[str, str] | tuple[str, str, str]) -> Script:
    return listed(("Fix the cart", first), *left, goal=GOAL)


#: A job of one edit that ends in round one, its last word given to *checks*.
def _job(*checks: str, left: tuple[tuple[str, str], ...] = ()) -> list[Script]:
    ran = [shell(check) for check in checks]
    return [
        *[_items("in_progress", *left), write(), *ran, _items("done", *left)],
        *[say("I ran it."), *ran, *[say("I ran it.")] * 5],
    ]


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    yield chat
    await chat.close()


def _set(project: Path, check: str, code: int) -> None:
    (project / f"{check}.code").write_text(str(code), encoding="utf-8")


# ── The five rounds ──────────────────────────────────────────────────────

BLOCKED = ("Send the invoice", "blocked", "No login")
OPEN = ("Update the prices", "pending")
ALL_THREE = [("blocked", BLOCKED[0]), ("open", OPEN[0]), ("unsettled", TEST)]


async def _used_up(chat: Chat) -> None:
    """A job whose rounds are used up: tests fail, one step blocked, one open."""
    rounds = [s for n in range(4) for s in (write(str(n)), shell(TEST), shell(BUILD), say("Next."))]
    ended = await chat.send(
        PAGE,
        *[_items("in_progress"), write(), shell(TEST), _items("done"), say("First pass.")],
        *rounds,
        *[write("5"), shell(TEST), shell(BUILD), _items("done", BLOCKED, OPEN)],
        *[say("I could not finish.")] * 4,
    )
    assert ended.outcome == "needs_you"
    assert sorted(named(ended)) == sorted(ALL_THREE)


@pytest.mark.parametrize("message", GO_AHEADS)
async def test_one_edit_and_a_build_settle_nothing(chat: Chat, project: Path, message: str) -> None:
    _set(project, "test", 1)
    await _used_up(chat)
    ended = await chat.send(message, write("6"), shell(BUILD), say("Continued, all done."))
    assert ended.outcome == "needs_you"
    assert sorted(named(ended)) == sorted(ALL_THREE)


async def test_what_was_settled_is_no_longer_named(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    await _used_up(chat)
    ended = await chat.send("continue", write("0", "test.code"), shell(TEST), say("Fixed."))
    # The tests pass now; the steps are where they were.
    assert named(ended) == [("blocked", BLOCKED[0]), ("open", OPEN[0])]
    done = _items("done", ("Send the invoice", "done"))
    ended = await chat.send("continue", write("7"), done, say("Done."), *[shell(BUILD), say("Ok.")])
    # One step is done and the other was dropped.
    assert (ended.outcome, named(ended)) == ("checked", [])


async def test_a_done_list_does_not_settle_the_tests(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    await _used_up(chat)
    done = _items("done", ("Send the invoice", "done"), ("Update the prices", "done"))
    ended = await chat.send("continue", write("6"), done, shell(BUILD), *[say("All done.")] * 4)
    assert ended.outcome != "checked"
    assert [text for _, text in named(ended)] == [TEST]


# ── The other endings ────────────────────────────────────────────────────


async def test_after_done_not_checked_the_command_stays_named(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    ended = await chat.send(PAGE, *_job(TEST, BUILD))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", TEST)])
    for _ in range(2):  # and by the ending after that one
        ended = await chat.send("continue", write(), shell(BUILD), say("Done."))
        assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", TEST)])


async def test_a_run_that_gave_no_result_stays_named(chat: Chat) -> None:
    ended = await chat.send(PAGE, *_job(PIPED))
    assert named(ended) == [("unsettled", PIPED)]
    ended = await chat.send("continue", write(), shell(BUILD), say("Done."))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", PIPED)])
    ended = await chat.send("continue", write(), shell(TEST), say("Done."))
    assert (ended.outcome, named(ended)) == ("checked", [])


async def test_a_check_that_still_failed_needs_the_person_until_something_ran(
    chat: Chat, project: Path
) -> None:
    _set(project, "test", 1)
    ended = await chat.send(PAGE, *_job(BUILD, TEST))
    assert (ended.outcome, named(ended)) == ("needs_you", [("check", TEST)])
    # Nothing ran after it: as far as anyone knows, it still fails.
    ended = await chat.send("continue", write(), say("Done."))
    assert (ended.outcome, named(ended)) == ("needs_you", [("check", TEST)])
    # Another check passed: nobody can tell, as within one job.
    ended = await chat.send("continue", write(), shell(BUILD), say("Done."))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", TEST)])


async def test_only_the_part_that_failed_stays(chat: Chat, project: Path) -> None:
    """The lint passed on its own after the line that failed at the tests."""
    _set(project, "test", 1)
    both = f"{LINT} && {TEST}"
    ended = await chat.send(PAGE, *_job(both, LINT))
    assert named(ended) == [("unsettled", both)]
    ended = await chat.send("continue", write("0", "test.code"), shell(TEST), say("Done."))
    assert (ended.outcome, named(ended)) == ("checked", [])


async def test_a_job_that_was_checked_leaves_nothing(chat: Chat) -> None:
    ended = await chat.send(PAGE, *_job(TEST))
    assert ended.outcome == "checked"
    ended = await chat.send("continue", write(), shell(BUILD), say("Done."))
    assert (ended.outcome, named(ended)) == ("checked", [])


# ── Turns without an ending ──────────────────────────────────────────────


async def test_a_turn_that_only_answers_has_no_ending(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    await _used_up(chat)
    ended = await chat.send("continue", say("The tests still fail; I need the tax rate."))
    assert (ended.outcome, ended.needs) == (None, [])
    # And it settles nothing.
    ended = await chat.send("continue", write("6"), shell(BUILD), say("Done."))
    assert sorted(named(ended)) == sorted(ALL_THREE)


async def test_a_check_that_passed_in_a_turn_without_an_ending_is_settled(
    chat: Chat, project: Path
) -> None:
    _set(project, "test", 1)
    await chat.send(PAGE, *_job(TEST, BUILD))
    _set(project, "test", 0)  # the person fixed it
    ended = await chat.send("Do the tests pass now?", shell(TEST), say("Yes, they pass."))
    assert ended.outcome is None
    ended = await chat.send("continue", write(), shell(BUILD), say("Done."))
    assert (ended.outcome, named(ended)) == ("checked", [])


async def test_a_check_that_failed_again_in_a_turn_without_an_ending_stays(
    chat: Chat, project: Path
) -> None:
    _set(project, "test", 1)
    await chat.send(PAGE, *_job(TEST, BUILD))
    await chat.send("Do the tests pass now?", shell(TEST), say("No, not yet."))
    ended = await chat.send("continue", write(), shell(BUILD), say("Done."))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", TEST)])


async def test_what_failed_in_a_turn_without_an_ending_is_not_added(
    chat: Chat, project: Path
) -> None:
    """Only what an ending named is carried: a question's failed command was no job."""
    _set(project, "test", 1)
    _set(project, "lint", 1)
    await chat.send(PAGE, *_job(TEST, BUILD))
    await chat.send("Does the lint pass?", shell(LINT), say("No."))
    ended = await chat.send("continue", write(), shell(BUILD), say("Done."))
    assert named(ended) == [("unsettled", TEST)]


# ── Another job ──────────────────────────────────────────────────────────


async def test_a_new_goal_ends_it(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    await _used_up(chat)
    goal = {**GOAL, "request": "Write the delivery page."}
    new = listed(("Write it", "in_progress"), goal=goal)
    done = listed(("Write it", "done"))
    script = [new, write(), shell(BUILD), done, say("Done."), shell(BUILD), *[say("Done.")] * 4]
    ended = await chat.send(NEXT_JOB, *script)
    assert (ended.outcome, named(ended)) == ("checked", [])
    ended = await chat.send("continue", write(), shell(BUILD), say("Done."))
    assert (ended.outcome, named(ended)) == ("checked", [])


@pytest.mark.goal_gate
@pytest.mark.parametrize(
    ("message", "stays"), [("continue", True), (NEXT_JOB, False)], ids=["go-ahead", "next job"]
)
async def test_a_goal_the_app_wrote_counts_by_what_the_person_asked(
    chat: Chat, project: Path, message: str, stays: bool
) -> None:
    """The app's goal lasts for one job, so the next always gets a new one. What
    the person wrote says whether it is another job."""
    _set(project, "test", 1)
    page = [write("a"), write("b"), write("c")]  # no goal: two come back, the app writes it
    ended = await chat.send(PAGE, *page, shell(TEST), shell(BUILD), say("Done."))
    assert named(ended) == [("unsettled", TEST)]
    ended = await chat.send(message, *page, shell(BUILD), say("Done."))
    assert [by_app for _, by_app in chat.goals()] == [True, True]
    assert named(ended) == ([("unsettled", TEST)] if stays else [])


# ── The log ──────────────────────────────────────────────────────────────


async def test_it_survives_a_restart(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    await _used_up(chat)
    await chat.restart()
    ended = await chat.send("continue", write("6"), shell(BUILD), say("Done."))
    assert sorted(named(ended)) == sorted(ALL_THREE)


async def test_a_run_the_log_has_lost_is_known_by_its_name(chat: Chat, project: Path) -> None:
    """A long chat's log drops its oldest events. The ending still names the command."""
    _set(project, "test", 1)
    await chat.send(PAGE, *_job(TEST, BUILD))
    await chat.restart()
    log = chat.session.event_log
    log.replace([e for e in log.all_events if e.type not in ("tool_call", "tool_result")])
    ended = await chat.send("continue", write(), shell(BUILD), say("Done."))
    assert named(ended) == [("unsettled", TEST)]
    ended = await chat.send("continue", write("0", "test.code"), shell(TEST), say("Done."))
    assert (ended.outcome, named(ended)) == ("checked", [])


@pytest.mark.parametrize("lost", [False, True], ids=["in the log", "lost"])
@pytest.mark.parametrize(
    ("line", "settled"),
    [
        (f"{TEST} | tail && {LINT}", True),
        (f"{TEST} | tail; {LINT}", True),
        # The code can be either one's, or says nothing of the first.
        (f"{LINT} && {TEST}", False),
        (f"{LINT}; {TEST}", False),
    ],
)
async def test_the_tests_pass_after_a_line_that_fell_short(
    chat: Chat, project: Path, line: str, settled: bool, lost: bool
) -> None:
    """When the log has lost the run, the reason still says which parts did."""
    _set(project, "test", 1)
    ended = await chat.send(PAGE, *_job(line, BUILD))
    assert set(named(ended)) == {("unsettled", line)}
    await chat.restart()
    log = chat.session.event_log
    gone = ("tool_call", "tool_result") if lost else ()
    log.replace([e for e in log.all_events if e.type not in gone])
    ended = await chat.send("continue", write("0", "test.code"), shell(TEST), say("Done."))
    left = [] if settled else [("unsettled", line)]
    assert (ended.outcome, named(ended)) == ("checked" if settled else "unchecked", left)


async def test_each_branch_has_its_own_last_ending(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    await chat.send("Write down three names for our new bakery.", say("Flour, Crumb, Rise."))
    await chat.send(PAGE, *_job(TEST, BUILD))
    # The message that started the job is edited: that job never was.
    other = "Write the opening hours into a file, please."
    ended = await chat.edit(1, other, *_job(BUILD))
    assert TEST not in [text for _, text in named(ended)]
    # Back on the first version, its ending counts again.
    await chat.branch(1, 0)
    ended = await chat.send("continue", write(), shell(BUILD), say("Done."))
    assert ("unsettled", TEST) in named(ended)


async def test_the_review_round_is_told_what_is_left(chat: Chat, project: Path) -> None:
    """The round would call it clean: the model is told which command has to pass."""
    _set(project, "test", 1)
    await chat.send(PAGE, *_job(TEST, BUILD))
    page = [write(), _items("done"), say("Done."), shell(BUILD), *[say("Done.")] * 4]
    ended = await chat.send("continue", *page)
    kinds = [e.kind for e in chat.session.event_log.all_events if isinstance(e, TodoLoop)]
    assert kinds[-1] == "review_unchecked"
    assert named(ended) == [("unsettled", TEST)]
    assert f"`{TEST}`" in chat.said()
