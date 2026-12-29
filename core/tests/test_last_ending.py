"""What the last ending named stays until it is settled (TD-5521).

Five rounds were used up with the tests failing, a step blocked and one open:
"Needs you", with all three named. The person wrote "continue", the model made
one edit and built, and the job was "Done and checked". Nothing had been settled.

Each test runs a chat of several turns through the real agent loop.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import GOAL, Chat, listed, met, named, say, shell, write
from tests.shell_told import BOTH, told
from tests.test_ending_table import BUILD, LINT, PIPED, TEST, project
from tstd.mock import Script
from tstd.protocol import DaemonEvent, TodoLoop, ToolCall, ToolResult, TurnComplete, UserTurn
from tstd.todo_loop import FREE_CHANGES
from tstd.turn_outcome import ending_of

__all__ = ["project", "told"]
PAGE = "Build the shop page with the prices of all our cakes."
NEXT_JOB = "Now write the delivery page, with a map and the hours."


def _items(first: str, *left: tuple[str, str] | tuple[str, str, str]) -> Script:
    return listed(("Fix the cart", first), *left, goal=GOAL)


#: A job of one edit that ends in round one, its last word given to *checks*. Then the
#: model has no more to say than that the goal is met.
def _job(*checks: str, left: tuple[tuple[str, str], ...] = ()) -> list[Script]:
    ran = [shell(check) for check in checks]
    return [
        *[_items("in_progress", *left), write(), *ran, _items("done", *left)],
        *[say("I ran it."), *ran],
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
#: "continue" takes up the open step. Sent back to it, the model says why it cannot do it.
#: Asked about the blocked one, it says that nothing is missing without it.
STUCK = [
    *[say("Continued, all done."), _items("done", BLOCKED, (OPEN[0], "blocked", "No price list"))],
    *[say("I could not finish."), shell(BUILD)],
]
STILL = [("blocked", OPEN[0]), ("unsettled", TEST)]
#: What "continue" did not take up of them, and what no other job does.
WAITS = [("blocked", BLOCKED[0])]
OLDER = [("blocked", BLOCKED[0]), ("open", OPEN[0])]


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


@pytest.mark.parametrize("message", ["continue", "Sí, sigue"])
async def test_one_edit_and_a_build_settle_nothing(chat: Chat, project: Path, message: str) -> None:
    _set(project, "test", 1)
    await _used_up(chat)
    ended = await chat.send(message, write("6"), shell(BUILD), *STUCK)
    assert ended.outcome == "needs_you"
    assert sorted(named(ended)) == sorted(STILL)


@pytest.mark.parametrize("message", ["Sí, arregla las pruebas", "fix the tests"])
async def test_a_message_that_takes_up_no_step_leaves_them_named(
    chat: Chat, project: Path, message: str
) -> None:
    """Whether it goes on with the list is not clear, so its steps are named and not its own."""
    _set(project, "test", 1)
    await _used_up(chat)
    ended = await chat.send(message, write("6"), shell(BUILD), say("Continued, all done."))
    assert ended.outcome == "unchecked"
    assert (named(ended), _before(ended)) == ([("unsettled", TEST)], OLDER)


async def test_what_was_settled_is_no_longer_named(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    await _used_up(chat)
    ended = await chat.send("continue", write("0", "test.code"), shell(TEST), *STUCK)
    # The tests pass now; the steps are where they were.
    assert (named(ended), _before(ended)) == ([("blocked", OPEN[0])], WAITS)
    done = _items("done", ("Send the invoice", "done"), (OPEN[0], "dropped", "Not wanted"))
    ended = await chat.send("continue", write("7"), done, say("Done."), shell(BUILD))
    # One step is done and the other was dropped.
    assert (ended.outcome, named(ended)) == ("checked", [("dropped", OPEN[0])])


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


@pytest.mark.parametrize("told", [False], indirect=True)
async def test_a_run_that_gave_no_result_stays_named(chat: Chat, told: bool) -> None:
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
    ended = await chat.send("How is it going?", say("The tests still fail."))
    assert (ended.outcome, named(ended), _before(ended)) == (None, [], OLDER)
    # And it settles nothing.
    ended = await chat.send("continue", write("6"), shell(BUILD), *STUCK)
    assert sorted(named(ended)) == sorted(STILL)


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


DELIVERY = {**GOAL, "request": "Write the delivery page."}
LAST = [("unsettled", TEST)]
_BY_HELPER = {"worker_id": "w1", "name": "fs_write", "tool_call_id": "h"}


def _before(ended: TurnComplete) -> list[tuple[str, str]]:
    return [(need.kind, need.text) for need in ended.before]


def _next(*between: Script, goal: Any = None, path: str = "delivery.py") -> list[Script]:
    """A job of its own: a list and a file that the one before it did not have."""
    script = [listed(("Write it", "in_progress"), goal=goal), write(path=path), *between]
    done = [listed(("Write it", "done")), say("Done."), shell(BUILD), *met("Done.", 4)]
    return [*script, shell(BUILD), *done]


def _rounds(chat: Chat) -> int:
    """The review rounds of the last turn."""
    events = chat.session.event_log.all_events
    began = max(at for at, e in enumerate(events) if isinstance(e, UserTurn))
    return sum(isinstance(e, TodoLoop) and e.kind == "review_started" for e in events[began:])


@pytest.mark.parametrize("goal", [DELIVERY, None], ids=["own goal", "no goal"])
@pytest.mark.parametrize(("check", "file"), [(TEST, "test"), (LINT, "lint")])
async def test_another_job_names_it_once_and_apart(
    chat: Chat, project: Path, goal: Any, check: str, file: str
) -> None:
    """Whether the model wrote a goal has no part in it."""
    _set(project, file, 1)
    await chat.send(PAGE, *_job(check, BUILD))
    ended = await chat.send(NEXT_JOB, *_next(goal=goal))
    left = [("unsettled", check)]
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], left)
    assert ending_of(ended) == (
        f"Done and checked. From before: {check} has not passed (exited with code 1)."
    )
    assert _rounds(chat) == 1
    third = _next(goal=goal, path="hours.py")
    ended = await chat.send("Then add our opening hours to the footer.", *third)
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], [])


async def test_the_steps_end_with_a_new_goal(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    await _used_up(chat)
    ended = await chat.send(NEXT_JOB, *_next(goal=DELIVERY))
    # The steps are still on the list, and no part of this job.
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], [*LAST, *OLDER])
    ended = await chat.send("continue", write(), shell(BUILD), *STUCK)
    assert sorted(named(ended)) == sorted(STILL)


async def test_a_go_ahead_takes_up_what_was_named_from_before(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    await chat.send(PAGE, *_job(TEST, BUILD))
    await chat.send(NEXT_JOB, *_next(goal=DELIVERY))
    ended = await chat.send("continue", write(path="delivery.py"), shell(BUILD), say("Done."))
    assert (ended.outcome, named(ended), _before(ended)) == ("unchecked", LAST, [])


@pytest.mark.parametrize(
    "message",
    [
        "Please fix the failing total test, it is still red.",
        "Los tests siguen fallando, arréglalo por favor.",
        "Look at what npm test prints and repair that.",
        "Yes, go on until the tests are all green please",
    ],
)
async def test_the_message_names_the_check(chat: Chat, project: Path, message: str) -> None:
    _set(project, "test", 1)
    await chat.send(PAGE, *_job(TEST, BUILD))
    ended = await chat.send(message, *_next(goal=DELIVERY))
    assert (ended.outcome, named(ended), _before(ended)) == ("unchecked", LAST, [])


@pytest.mark.parametrize(
    ("command", "message", "counts"),
    [
        (LINT, "Please repair what the lint finds in the cart.", True),
        ("npm run typecheck", "The type check should pass, please see to it.", True),
        (BUILD, "Build a page for the opening hours of our shop.", True),
        (BUILD, "Write a page for the opening hours of our shop.", False),
        # A test of another kind, and a word that only holds the name.
        (LINT, "Write a test for the opening hours of our shop.", False),
        (TEST, "Write a page with the latest testimonials of our guests.", False),
    ],
)
async def test_the_kind_of_check_is_named_by_its_word(
    chat: Chat, project: Path, command: str, message: str, counts: bool
) -> None:
    name = command.rpartition(" ")[2]
    _set(project, name, 1)
    await chat.send(PAGE, *_job(command, *([BUILD] if command != BUILD else [TEST])))
    other = [write(path="hours.py"), shell("npm run format"), say("Done.")]
    _set(project, "format", 0)
    ended = await chat.send(message, *other)
    left = [("unsettled", command)]
    assert (named(ended), _before(ended)) == ((left, []) if counts else ([], left))


@pytest.mark.parametrize(
    ("change", "counts"),
    [
        (write("y"), True),
        (shell("sed -i s/x/y/ notes.py"), True),
        (shell("rm notes.py"), True),
        (shell("cat notes.py"), False),
        (write("y", path="other/notes.py"), False),
    ],
    ids=["by a tool", "by a command", "removed", "only read", "another folder's"],
)
async def test_a_job_that_changes_the_same_file(
    chat: Chat, project: Path, change: Script, counts: bool
) -> None:
    """Whatever the person wrote, and also in the middle of the turn."""
    _set(project, "test", 1)
    await chat.send(PAGE, *_job(TEST, BUILD))
    ended = await chat.send(NEXT_JOB, *_next(change, goal=DELIVERY))
    assert (named(ended), _before(ended)) == ((LAST, []) if counts else ([], LAST))


async def test_a_file_the_first_job_changed_by_a_command(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    edit = shell("echo 1 > prices.txt")
    page = [_items("in_progress"), edit, shell(TEST), shell(BUILD), _items("done")]
    await chat.send(PAGE, *page, *[say("I ran it."), shell(TEST), shell(BUILD)], say("Done."))
    ended = await chat.send(NEXT_JOB, *_next(write("2", path="prices.txt"), goal=DELIVERY))
    assert (ended.outcome, named(ended)) == ("unchecked", LAST)


async def test_a_file_the_first_job_changed_by_a_helper(
    chat: Chat, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set(project, "test", 1)
    log = chat.session.event_log
    add = log.add

    async def helped(event: DaemonEvent) -> Any:
        """A helper of the job writes the prices before the job runs the tests."""
        if isinstance(event, ToolCall) and event.name == "shell":
            asked = {"path": "prices.txt", "content": "1"}
            await add(event.model_copy(update=_BY_HELPER | {"arguments": asked}))
        return await add(event)

    monkeypatch.setattr(log, "add", helped)
    await chat.send(PAGE, *_job(TEST, BUILD))
    monkeypatch.setattr(log, "add", add)
    ended = await chat.send(NEXT_JOB, *_next(write("2", path="prices.txt"), goal=DELIVERY))
    assert (ended.outcome, named(ended)) == ("unchecked", LAST)


@pytest.mark.parametrize("by", ["the job", "a helper"])
async def test_a_file_that_nobody_could_change(
    chat: Chat, project: Path, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """The first job's write of the prices failed, so the next one's is its own."""
    _set(project, "test", 1)
    (project / "prices").write_text("", encoding="utf-8")  # a file, not a folder
    log = chat.session.event_log
    add = log.add
    refused = ToolResult(
        seq=1, session_id="s", tool_call_id="h", status="error", output="", worker_id="w1"
    )

    async def helped(event: DaemonEvent) -> Any:
        if isinstance(event, ToolCall) and event.name == "shell":
            asked = {"path": "prices/cakes.txt", "content": "1"}
            await add(event.model_copy(update=_BY_HELPER | {"arguments": asked}))
            await add(refused.model_copy())
        return await add(event)

    if by == "a helper":
        monkeypatch.setattr(log, "add", helped)
        await chat.send(PAGE, *_job(TEST, BUILD))
        monkeypatch.setattr(log, "add", add)
    else:
        await chat.send(PAGE, write("1", path="prices/cakes.txt"), *_job(TEST, BUILD))
    (project / "prices").unlink()
    ended = await chat.send(NEXT_JOB, *_next(write("2", path="prices/cakes.txt"), goal=DELIVERY))
    assert (named(ended), _before(ended)) == ([], LAST)


TESTS = "Run the tests"


@pytest.mark.parametrize(
    ("step", "now", "counts"),
    [
        (OPEN[0], ["in_progress", "done"], True),
        (OPEN[0], ["done"], True),
        (BLOCKED[0], ["in_progress", "done"], True),
        # Nobody works on it.
        (OPEN[0], ["pending"], False),
        ("Fix the prices", ["in_progress", "done"], False),
        # It was done: this is another job's step of that name.
        ("Fix the cart", ["in_progress", "done"], False),
        ("Fix the cart", ["pending", "in_progress", "done"], False),
    ],
)
async def test_a_job_that_works_on_the_same_step(
    chat: Chat, project: Path, step: str, now: list[str], counts: bool
) -> None:
    """One that was open or blocked when the job ended that left the check."""
    _set(project, "test", 1)
    await _used_up(chat)
    lists = [listed(("Write it", "in_progress"), (step, status)) for status in now]
    ended = await chat.send(NEXT_JOB, *_next(*lists, goal=DELIVERY))
    # The steps of that job that nobody took up are named besides.
    older = [need for need in OLDER if need[1] != step or now == ["pending"]]
    left = (LAST, sorted(older)) if counts else ([], sorted([*LAST, *older]))
    assert (named(ended), sorted(_before(ended))) == left


@pytest.mark.parametrize("status", ["pending", "in_progress"])
async def test_a_step_that_was_being_worked_is_not_taken_up_by_another_job(
    project: Path, status: str
) -> None:
    """The next list does not name it, and the app sets it to pending beside the new one's."""
    chat = Chat(project, review_rounds=1)
    _set(project, "test", 1)
    left = (OPEN[0], status)
    first = [_items("in_progress"), write(), shell(TEST), _items("done"), say("Done.")]
    last = [shell(TEST), _items("done", left), write("2"), *met("Done.", 3)]
    ended = await chat.send(PAGE, *first, *last)
    assert named(ended) == [("open", OPEN[0]), ("check", TEST)]
    ended = await chat.send(NEXT_JOB, *_next(goal=DELIVERY))
    await chat.close()
    assert chat.steps() == [("Write it", "done"), (OPEN[0], "pending")]
    assert (ended.outcome, named(ended)) == ("checked", [])
    assert _before(ended) == [*LAST, ("open", OPEN[0])]


async def _does(chat: Chat, step: str) -> TurnComplete:
    """A job of its own that works on *step*, which the list has from before."""
    begun, done = listed((step, "in_progress"), goal=DELIVERY), listed((step, "done"))
    script = [begun, write(path="other.py"), shell(BUILD), done, say("Done."), shell(BUILD)]
    return await chat.send("Here is what was missing for it, please do that now.", *script)


async def test_a_step_of_the_job_before_that_one(chat: Chat, project: Path) -> None:
    """The second job left the check, and had nothing to do with the step of the first."""
    left = [_items("in_progress", BLOCKED), write(), shell(BUILD), _items("done", BLOCKED)]
    ended = await chat.send(PAGE, *left, say("Built."), shell(BUILD))
    assert named(ended) == [("blocked", BLOCKED[0])]
    _set(project, "test", 1)
    ended = await chat.send(NEXT_JOB, *_next(shell(TEST), goal=DELIVERY))
    assert (named(ended), _before(ended)) == (LAST, WAITS)
    ended = await _does(chat, BLOCKED[0])
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], LAST)


async def test_a_step_that_was_dropped_and_is_asked_for_after_all(
    chat: Chat, project: Path
) -> None:
    _set(project, "test", 1)
    gone = (OPEN[0], "dropped", "Nobody asked for it")
    ended = await chat.send(PAGE, *_job(TEST, BUILD, left=(gone,)))
    assert named(ended) == [*LAST, ("dropped", OPEN[0])]
    ended = await _does(chat, OPEN[0])
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], LAST)


async def test_a_step_that_every_list_has(chat: Chat, project: Path) -> None:
    """The lint was red before the first job, and every job ends with "Run the tests"."""
    _set(project, "lint", 1)
    outcomes = []
    for page, ran in (("rules", [LINT, TEST]), ("hours", [TEST]), ("prices", [TEST])):
        goal = {**GOAL, "request": f"Write the page {page}."}
        steps = [f"Write {page}", TESTS]
        checks = [shell(check) for check in ran]
        first = listed((steps[0], "in_progress"), (steps[1], "pending"), goal=goal)
        then = listed((steps[0], "done"), (steps[1], "in_progress"), goal=goal)
        done = listed(*[(step, "done") for step in steps], goal=goal)
        script = [first, write(path=f"{page}.py"), then, *checks, done, say("Done."), *checks]
        message = f"Please write a page about the {page} of our shop, with a picture."
        ended = await chat.send(message, *script, *met("Done.", 4))
        outcomes.append((ended.outcome, named(ended), _before(ended)))
    lint = [("unsettled", LINT)]
    assert outcomes == [("unchecked", lint, []), ("checked", [], lint), ("checked", [], [])]


@pytest.mark.parametrize("code", [0, 1])
async def test_a_job_that_runs_the_check_itself(chat: Chat, project: Path, code: int) -> None:
    _set(project, "test", 1)
    await chat.send(PAGE, *_job(TEST, BUILD))
    fixed = write(str(code), path="test.code")
    ended = await chat.send(NEXT_JOB, *_next(fixed, shell(TEST), goal=DELIVERY))
    assert (named(ended), _before(ended)) == (LAST if code else [], [])


async def test_a_job_that_runs_a_part_of_the_line(chat: Chat, project: Path) -> None:
    """The lint is this job's from then on; the tests are still from before."""
    _set(project, "test", 1)
    _set(project, "lint", 1)
    line = f"{LINT}; a=$?; {TEST}; b=$?; exit $((a | b))"
    await chat.send(PAGE, *_job(line, BUILD))
    ended = await chat.send(NEXT_JOB, *_next(shell(LINT), goal=DELIVERY))
    assert (named(ended), _before(ended)) == ([("unsettled", LINT)], [("unsettled", line)])


async def test_a_line_with_one_check_that_can_no_longer_be_run(chat: Chat, project: Path) -> None:
    """The tests of that line still count, and are named until they pass."""
    package = project / "package.json"
    package.write_text(json.dumps({"scripts": {"test": "x", "build": "x"}}), encoding="utf-8")
    line, message = "npm run typecheck && npm test", "Please mend the tests of the cart, too."
    _set(project, "test", 1)
    _set(project, "typecheck", 0)
    ended = await chat.send(PAGE, *_job(line, BUILD))
    assert named(ended) == [("unsettled", line)]
    for page in ("a.py", "b.py"):
        ended = await chat.send(message, write(path=page), shell(BUILD), say("Done."))
        assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", line)])


@pytest.mark.parametrize("blank", [" ", "  ", "\n  "], ids=["one blank", "two", "a line break"])
async def test_a_page_check_that_failed_passes_in_the_next_job(
    chat: Chat, project: Path, blank: str
) -> None:
    """What its question said is over when the same line ends with 0, also when it is
    run as the ending showed it."""
    line = "if [ ! -s about.html ]; then echo missing; exit 1; fi"
    ended = await chat.send(PAGE, *_job(line.replace("; ", f";{blank}"), BUILD))
    assert named(ended) == [("unsettled", line)]
    page = write(path="about.html")
    ended = await chat.send("continue", page, shell(line), shell(BUILD), say("Done."))
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], [])


async def test_a_check_that_can_no_longer_be_run(chat: Chat, project: Path) -> None:
    """It is named, also after a go-ahead, but holds up no job unless one runs it."""
    package = project / "package.json"
    package.write_text(json.dumps({"scripts": {"test": "x", "build": "x"}}), encoding="utf-8")
    (project / "typecheck.code").write_text("1", encoding="utf-8")
    missing = [("unsettled", "npm run typecheck")]
    ended = await chat.send(PAGE, *_job("npm run typecheck", BUILD))
    assert named(ended) == missing
    ended = await chat.send("continue", write(), shell(BUILD), say("Done."))
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], missing)
    ended = await chat.send(NEXT_JOB, *_next(shell("npm run typecheck"), goal=DELIVERY))
    assert (ended.outcome, named(ended), _before(ended)) == ("unchecked", missing, [])
    ended = await chat.send("Then add our opening hours to the footer.", *_next(path="hours.py"))
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], missing)
    ended = await chat.send("Now our phone number goes there as well.", *_next(path="phone.py"))
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], [])


OLD_TESTS = {
    "pytest": ("pytest tests/test_old.py -q", "tests/test_old.py"),
    "unittest": ("python3 -m unittest tests.test_old", "tests/test_old.py"),
    "node --test": ("node --test tests/old.test.js", "tests/old.test.js"),
}


def _old_test(project: Path, kind: str) -> tuple[str, str]:
    """A test that fails for as long as it is there."""
    command, file = OLD_TESTS[kind]
    (project / "tests").mkdir()
    (project / "tests" / "test_new.py").write_text("", encoding="utf-8")
    (project / file).write_text("raise SystemExit(1)", encoding="utf-8")
    for program in ("pytest", "python3"):  # stand-ins, beside that of node
        (project.parent / "bin" / program).write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        (project.parent / "bin" / program).chmod(0o755)
    return command, file


@pytest.mark.parametrize("kind", OLD_TESTS)
@pytest.mark.parametrize("change", ["rm {}", "git mv {0} tests/kept_{1} || mv {0} tests/kept_{1}"])
async def test_a_test_file_that_the_job_took_away(
    chat: Chat, project: Path, kind: str, change: str
) -> None:
    """Removed or renamed after it had failed; everything that is left passes."""
    command, file = _old_test(project, kind)
    began = [_items("in_progress"), write(), shell(command)]
    took = shell(change.format(file, Path(file).name))
    done = [shell(BUILD), _items("done"), say("It is gone.")]
    ended = await chat.send(PAGE, *began, took, *done, shell(BUILD), *met("Fine.", 4))
    left = [("unsettled", command)]
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], left)
    ended = await chat.send(NEXT_JOB, *_next(write("y"), goal=DELIVERY))
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], [])


@pytest.mark.parametrize(
    ("message", "again"), [("Make it blue.", False), ("continue", True)], ids=["order", "go-ahead"]
)
async def test_a_check_that_is_gone_is_named_again_after_a_go_ahead_only(
    chat: Chat, project: Path, message: str, again: bool
) -> None:
    """As a step is (test_left_steps.py): not at every short order."""
    command, file = _old_test(project, "pytest")
    began = [_items("in_progress"), write(), shell(command), shell(f"rm {file}")]
    await chat.send(PAGE, *began, shell(BUILD), _items("done"), say("It is gone."), shell(BUILD))
    ended = await chat.send(message, write("x"), shell(BUILD), say("Done."), *met("Yes.", 2))
    left = [("unsettled", command)] if again else []
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], left)


@pytest.mark.parametrize("kind", OLD_TESTS)
async def test_a_test_file_that_a_later_message_has_removed(
    chat: Chat, project: Path, kind: str
) -> None:
    command, file = _old_test(project, kind)
    left = [("unsettled", command)]
    ended = await chat.send(PAGE, *_job(command, BUILD))
    assert (ended.outcome, named(ended)) == ("unchecked", left)
    ask = "That test is out of date, please remove it. The others should pass."
    ran = [shell(f"rm {file}"), write(), shell(BUILD), say("Removed; the others pass.")]
    ended = await chat.send(ask, *ran)
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], left)
    ended = await chat.send("Now a comment in that file.", *_next(write("y"), goal=DELIVERY))
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], [])


async def test_a_test_file_that_came_back_counts_again(chat: Chat, project: Path) -> None:
    """It was away when the first review round began, and is there at the end."""
    command, file = _old_test(project, "pytest")
    began = [_items("in_progress"), write(), shell(command), shell(f"mv {file} old.txt")]
    first = [shell(BUILD), _items("done"), say("Done.")]
    back = [shell(f"mv old.txt {file}"), shell(BUILD), *met("It is back.", 4)]
    ended = await chat.send(PAGE, *began, *first, *back)
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", command)])
    assert _before(ended) == []


async def test_a_test_that_one_line_runs_and_removes(chat: Chat, project: Path) -> None:
    command, file = _old_test(project, "pytest")
    line = f"{command}; rm {file}"
    ended = await chat.send(PAGE, *_job(line, BUILD))
    assert (ended.outcome, _before(ended)) == ("checked", [("unsettled", line)])


@pytest.mark.parametrize("file", ["tests/test_new.py", "t.py"])
async def test_a_line_that_removes_something_else(chat: Chat, project: Path, file: str) -> None:
    """The test it names never was there, so it checked nothing."""
    _old_test(project, "pytest")
    (project / "t.py").write_text("", encoding="utf-8")
    line = f"pytest tests/test_none.py; rm {file}"
    ended = await chat.send(PAGE, *_job(line, BUILD))
    assert (ended.outcome, _before(ended)) == ("unchecked", [])


async def test_a_test_file_that_is_there_still_counts(chat: Chat, project: Path) -> None:
    command, _ = _old_test(project, "pytest")
    ended = await chat.send(PAGE, *_job(command, "rm tests/test_new.py", BUILD))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", command)])


async def test_nothing_passed_after_the_test_was_taken_away(chat: Chat, project: Path) -> None:
    command, file = _old_test(project, "pytest")
    began = [_items("in_progress"), write(), shell(command), shell(f"rm {file}")]
    ended = await chat.send(PAGE, *began, _items("done"), *met("It is gone.", 5))
    assert ended.outcome == "unchecked"
    assert _before(ended) == [("check", command)]


async def test_the_model_is_told_which_count(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    await chat.send(PAGE, *_job(TEST, BUILD))
    await chat.send("Which cakes do we sell most of?", say("The carrot cake."))
    told = chat.said()
    assert "From before." in told
    assert "- `npm test`: exited with code 1" in told
    await chat.send("continue", say("Which prices?"))
    assert "these count until they pass" in chat.said()
    assert "From before." not in chat.said()


@pytest.mark.goal_gate
@pytest.mark.parametrize(
    ("message", "stays"), [("continue", True), (NEXT_JOB, False)], ids=["go-ahead", "next job"]
)
async def test_a_goal_the_app_wrote_counts_by_what_the_person_asked(
    chat: Chat, project: Path, message: str, stays: bool
) -> None:
    """The app's goal lasts for one job: "continue" goes on with it, and the next
    job gets a new one."""
    _set(project, "test", 1)
    page = [write("a"), write("b"), write("c")]  # no goal: two come back, the app writes it
    ended = await chat.send(PAGE, *page, shell(TEST), shell(BUILD), say("Done."))
    assert named(ended) == [("unsettled", TEST)]
    file = "notes.py" if stays else "delivery.py"
    more = [write(str(n), path=file) for n in range(FREE_CHANGES + len(page))]
    ended = await chat.send(message, *more, shell(BUILD), say("Done."))
    assert [by_app for _, by_app in chat.goals()] == ([True] if stays else [True, True])
    assert (named(ended), _before(ended)) == ((LAST, []) if stays else ([], LAST))


@pytest.mark.goal_gate
async def test_the_goal_of_the_app_names_the_job_before(chat: Chat, project: Path) -> None:
    """A go-ahead with the words of a job of its own keeps its meaning."""
    _set(project, "test", 1)
    page = [write("a"), write("b"), write("c")]  # no goal: two come back, the app writes it
    ended = await chat.send(PAGE, *page, shell(TEST), shell(BUILD), say("Done."))
    assert named(ended) == LAST
    longer = "Yes please, keep at it until it works"
    # In a chat that has had a goal the first changes need none.
    more = [write(str(n)) for n in range(FREE_CHANGES)]
    ended = await chat.send(longer, *more, *page, shell(BUILD), say("Done."))
    assert (ended.outcome, named(ended)) == ("unchecked", LAST)
    left = f"(The job before it ended with work left: {PAGE})"
    assert chat.goals() == [(PAGE, True), (f"{longer} {left}", True)]
    # That goal stands for the one that goes on with it.
    ended = await chat.send("continue", *more, *page, shell(BUILD), say("Done."))
    assert (ended.outcome, named(ended), len(chat.goals())) == ("unchecked", LAST, 2)


@pytest.mark.goal_gate
async def test_a_job_after_one_that_was_checked_has_its_own_words(chat: Chat) -> None:
    page = [write("a"), write("b"), write("c")]
    await chat.send(PAGE, *page, shell(BUILD), say("Done."))
    more = [write(str(n)) for n in range(FREE_CHANGES)]  # these need no goal
    await chat.send(NEXT_JOB, *more, *page, shell(BUILD), say("Done."))
    assert chat.goals() == [(PAGE, True), (NEXT_JOB, True)]


# ── The log ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("message", [NEXT_JOB, "continue"], ids=["next job", "go-ahead"])
async def test_what_is_from_before_survives_a_restart(
    chat: Chat, project: Path, message: str
) -> None:
    _set(project, "test", 1)
    await chat.send(PAGE, *_job(TEST, BUILD))
    if message == "continue":
        await chat.send(NEXT_JOB, *_next(goal=DELIVERY))
    await chat.restart()
    ended = await chat.send(message, *_next(goal=DELIVERY, path="hours.py"))
    counts = message == "continue"
    assert (named(ended), _before(ended)) == ((LAST, []) if counts else ([], LAST))


async def test_the_message_of_the_next_job_is_edited(chat: Chat, project: Path) -> None:
    """What the first version of it named is no part of the second."""
    _set(project, "test", 1)
    await chat.send(PAGE, *_job(TEST, BUILD))
    await chat.send(NEXT_JOB, *_next(goal=DELIVERY))
    ended = await chat.edit(1, "Write the hours page, with a map of the shop.", *_next())
    assert (ended.outcome, named(ended), _before(ended)) == ("checked", [], LAST)
    ended = await chat.edit(1, "continue", write(), shell(BUILD), say("Done."))
    assert (ended.outcome, named(ended), _before(ended)) == ("unchecked", LAST, [])


async def test_it_survives_a_restart(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    await _used_up(chat)
    await chat.restart()
    ended = await chat.send("continue", write("6"), shell(BUILD), *STUCK)
    assert sorted(named(ended)) == sorted(STILL)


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


@pytest.mark.parametrize("told", BOTH, indirect=True)
@pytest.mark.parametrize("lost", [False, True], ids=["in the log", "lost"])
@pytest.mark.parametrize(
    ("line", "settled"),
    [
        (f"{TEST} | tail && {LINT}", True),
        (f"{TEST} | tail; {LINT}", True),
        # The code can be either one's, or says nothing of the first, but the shell knows.
        (f"{LINT} && {TEST}", False),
        (f"{LINT}; {TEST}", False),
    ],
)
async def test_the_tests_pass_after_a_line_that_fell_short(
    chat: Chat, project: Path, line: str, settled: bool, lost: bool, told: bool
) -> None:
    """When the log has lost the run, the reason still says which parts did."""
    settled = settled or told
    _set(project, "test", 1)
    ended = await chat.send(PAGE, *_job(line, BUILD))
    assert set(named(ended)) == {("unsettled", line)}
    if told:
        assert [need.reason for need in ended.needs] == [f"exited with code 1: {TEST}"]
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


async def test_each_branch_has_its_own_unclear_end(chat: Chat) -> None:
    """What a reply named as not done is asked about again on that branch only."""
    missing = [say("Not done: the footer\n\nGoal: met")] * 2
    ended = await chat.send(PAGE, write(), shell(BUILD), say("Written."), *missing)
    assert (named(ended), chat.session.left_unclear) == ([("unclear", "the footer")], "the footer")
    await chat.edit(0, "Write the opening hours into a file, please.", *_job(BUILD))
    assert chat.session.left_unclear is None
    await chat.branch(0, 0)
    assert chat.session.left_unclear == "the footer"


async def test_the_review_round_is_told_what_is_left(chat: Chat, project: Path) -> None:
    """The round would call it clean: the model is told which command has to pass."""
    _set(project, "test", 1)
    await chat.send(PAGE, *_job(TEST, BUILD))
    page = [write(), _items("done"), say("Done."), shell(BUILD)]
    ended = await chat.send("continue", *page)
    kinds = [e.kind for e in chat.session.event_log.all_events if isinstance(e, TodoLoop)]
    assert kinds[-1] == "review_unchecked"
    assert named(ended) == [("unsettled", TEST)]
    assert f"`{TEST}`" in chat.said()
