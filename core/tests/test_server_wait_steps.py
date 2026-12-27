"""What is known of the finished steps goes on after the wait for the model server.

As in test_server_wait_todo.py, each case is played twice: the server comes back
while TST Desk runs, and after a restart in between. The question about a step, a
step put back once and what one was left with are the same after both.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.machine_helpers import loopback_serve
from tests.test_server_wait_todo import _outage
from tests.test_step_circles import (
    ENDING,
    GOAL,
    LEFT,
    NO,
    NO_WORD,
    STEP,
    UNSURE,
    YES,
    _fates,
    _file,
    _finish,
    _left,
    _look,
    _marks,
    _named,
    _quick,
    _refused,
    _say,
    _step_fates,
)
from tests.test_todo_loop import _call, _kinds
from tstd.config import LoopConfig
from tstd.goal_steps import TurnGoalSteps
from tstd.mock import Script
from tstd.protocol import TaskListItem, WorkGoal
from tstd.session import Session
from tstd.task_list import set_task_list
from tstd.tools.results import ToolResult

pytestmark = [pytest.mark.server_wait, pytest.mark.goal_gate]

both = pytest.mark.parametrize("restart", [False, True], ids=["same-run", "restart"])


@pytest.fixture(autouse=True)
def _waits_until_told(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    monkeypatch.setattr("tstd.server_wait.FIRST_WAIT", 60.0)
    monkeypatch.setattr("tstd.server_wait.LONGEST_WAIT", 60.0)


SILENT = _say("The page is up.")
#: A step put back and left after its second no, and an ending that never settles it.
SHORT = [
    *[_marks((STEP, "in_progress"), goal=True), _file(), _quick(0)],
    *LEFT,
    *[_quick(0), SILENT, SILENT, SILENT],
]


@both
@pytest.mark.parametrize("cut", range(5, len(SHORT)))
async def test_a_step_is_put_back_once_and_named_wherever_the_server_goes_down(
    tmp_path: Path, cut: int, restart: bool
) -> None:
    before, after = SHORT[:cut], SHORT[cut:]
    async with _outage(tmp_path, before, after, "Write the page.", restart=restart) as played:
        session, ended = played.session, played.ended
        assert _fates(session) == ["back", "left"]
        assert _named(session) == 1
        assert _kinds(session).count("review_started") == 1
        assert (ended.outcome, _left(ended)) == ("unchecked", [ENDING, NO_WORD])
        assert played.calls == len(SHORT) + 1


#: The turn ends here, whatever became of the step.
OVER = [_marks((STEP, "blocked", "Enough for a test")), *[SILENT] * 6]
#: What was known before the outage, what the model does after it, and what comes of it.
KNOWN: dict[str, tuple[list[Script], list[Script], list[str]]] = {
    "the-check-passed": ([_file(), _quick(0)], _finish(YES), ["meets"]),
    "nothing-was-checked": ([_file()], _finish(YES), ["back"]),
    "the-check-failed": ([_file(), _quick(3)], _finish(YES), ["back"]),
    "which-file-was-edited": ([_file()], [_look("other.md"), *_finish(YES)], ["back"]),
    "a-check-that-ends-as-it-did": (
        [_file(), _quick(0), *_finish(NO)],
        [_quick(0), *_finish(NO)],
        ["back", "left"],
    ),
    "a-check-that-ends-otherwise": (
        [_file(), _quick(0), *_finish(NO)],
        [_quick(3), *_finish(NO)],
        ["back", "back"],
    ),
}


@both
@pytest.mark.parametrize(("before", "after", "fates"), KNOWN.values(), ids=KNOWN)
async def test_what_the_checks_said_is_known_after_the_outage(
    tmp_path: Path, before: list[Script], after: list[Script], fates: list[str], restart: bool
) -> None:
    start = [_marks((STEP, "in_progress"), goal=True), *before]
    end = [*after, *OVER]
    async with _outage(tmp_path, start, end, "Write the page.", restart=restart) as played:
        assert _fates(played.session) == fates


BACKUP = "tar -czf notes.tar.gz page.html"
WORDS = [_say("I will do it now."), _say("The backup is made."), _say("I did not make it.")]


@both
@pytest.mark.parametrize("cut", [1, 2], ids=["once", "after the words"])
async def test_a_call_that_never_ran_is_named_after_the_outage(
    tmp_path: Path, cut: int, restart: bool
) -> None:
    """The words after it are sent back once, before the outage or after it."""
    script = [_call("shell", command=BACKUP), *WORDS]
    message = "Is the build still fine?"
    async with _outage(tmp_path, script[:cut], script[cut:], message, restart=restart) as played:
        assert played.ended.not_run == f"Not run: {BACKUP}"
        # The outage, the script, and the one reply after the comparison: nothing asked twice.
        assert played.calls == 6


@both
async def test_the_goal_is_asked_for_as_often_as_without_an_outage(
    tmp_path: Path, restart: bool
) -> None:
    """The file came back twice: then the app writes the goal, and the third try runs."""
    script = [_file(), _file(), _file(), *OVER]
    async with _outage(tmp_path, script[:2], script[2:], "Write it.", restart=restart) as played:
        assert _refused(played.session) == 2


@both
async def test_an_edit_still_waits_for_the_check(tmp_path: Path, restart: bool) -> None:
    before = [_marks((STEP, "in_progress"), goal=True), _file(), *_finish(UNSURE)]
    after = [_file("b.html"), _look(), _file("b.html"), *OVER]
    async with _outage(tmp_path, before, after, "Write the page.", restart=restart) as played:
        assert _refused(played.session) == 1
        assert (tmp_path / "ws" / "b.html").exists()


@both
async def test_a_change_it_stays_unsure_of_is_left_after_the_outage(
    tmp_path: Path, restart: bool
) -> None:
    check = _quick(0, UNSURE)
    before = [_marks((STEP, "in_progress"), goal=True), _file(), check, check]
    after = [check, *OVER]
    async with _outage(
        tmp_path,
        before,
        after,
        "Write the page.",
        restart=restart,
        loop=LoopConfig(goal_check="per_change"),
    ) as played:
        waits, left = ("not_sure", False), ("not_sure", True)
        assert _step_fates(played.session)[:3] == [waits, waits, left]


async def test_all_of_it_goes_through_the_chats_row(tmp_path: Path) -> None:
    """With what an earlier turn left; and a row from before this was kept has none of it."""

    async def ran(steps: TurnGoalSteps, name: str, **arguments: str) -> None:
        steps.before_batch()
        result = ToolResult(tool_call_id="1", name=name, status="success", output="exit code: 0")
        await steps.after_batch([], [(name, arguments)], [result])

    async def finish(steps: TurnGoalSteps, name: str, answer: str) -> None:
        for status in ("in_progress", "done"):
            steps.before_batch()
            item = TaskListItem.model_validate({"content": name, "status": status})
            await set_task_list(session, [item], WorkGoal(**GOAL))
            await steps.after_batch([], [], [])
        await steps.on_reply(answer, [])

    session = Session(str(tmp_path))
    first = TurnGoalSteps(session, "first")
    await ran(first, "fs_write", path="a.html")
    await ran(first, "shell", command="pytest -q")
    await finish(first, STEP, NO)
    await finish(first, STEP, NO)

    steps = TurnGoalSteps(session, "second")
    await ran(steps, "fs_write", path="b.html")
    await finish(steps, "Write the style sheet", UNSURE)
    place = json.loads(json.dumps(steps.place()))
    assert set(steps._short) == steps._carried == {STEP}
    assert steps.needs_check and steps.unchecked

    session.goal_steps = None
    again = TurnGoalSteps(session, "second", place={"steps": place})
    assert json.loads(json.dumps(again.place())) == place
    for name in ("_short", "_carried", "_reopened_at", "needs_check", "unchecked", "shortfall"):
        assert getattr(again, name) == getattr(steps, name), name
    for name in ("changes", "_files", "_passed", "last", "last_command"):
        assert getattr(again._checks, name) == getattr(steps._checks, name), name
    session.goal_steps = None
    assert TurnGoalSteps(session, "second", place={"touched": True}).short == {}
