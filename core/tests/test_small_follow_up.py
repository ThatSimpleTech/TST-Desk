"""What a small message costs in a chat that has had a goal.

A first job writes its goal and its list, and is reviewed. "The button is too small"
after it needs neither: it is done, and compared once with what was asked.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import left_before
from tests.obedient_model import CHECK, Job, ObedientModel, batch, shell, write
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_goal_end import _asked, _goal, _items
from tests.test_shell_tools import make_shell_dispatcher
from tests.test_todo_loop import _call, _kinds, _list, _notes, _quick, _say
from tstd.config import LoopConfig
from tstd.mock import MockProvider
from tstd.protocol import GoalCheck, TaskListItem, ToolResult, TurnComplete, WorkGoal
from tstd.router import TierRouter
from tstd.session import Session
from tstd.todo_loop import TurnTodoLoop

# The goal gate runs here as it does in the app.
pytestmark = pytest.mark.goal_gate

OLD_GOAL = WorkGoal(request="Build the page", quality="It looks right", check="Open it")
COMPARED = "Before you end, compare the work"
NO_GOAL = "Not run: write the goal first"

DONE = [TaskListItem(content="Header", status="done")]
#: A job that asked the person something.
ASKED = [
    *DONE,
    TaskListItem(
        content="Colour of the header", status="blocked", note="which colour the header gets"
    ),
]
#: A job that the person stopped halfway.
STOPPED = [
    *DONE,
    TaskListItem(content="Menu", status="in_progress"),
    TaskListItem(content="Footer", status="pending"),
]


async def _chat(
    workspace: Path,
    mock: MockProvider,
    seed: list[TaskListItem],
    goal: WorkGoal | None = OLD_GOAL,
    **loop: Any,
) -> Session:
    """A chat that has *seed* and *goal* from its last job."""
    (workspace / "a.txt").write_text("a")
    session = Session(str(workspace))
    session.task_list, session.work_goal = list(seed), goal
    dispatcher = make_shell_dispatcher(workspace)
    config = make_config().model_copy(update={"loop": LoopConfig(**loop)})
    router = TierRouter(lead_turns=200)
    await start_loop(session, router, mock, config, dispatcher.registry, dispatcher)
    return session


async def _tell(session: Session, message: str, turn: int = 1) -> TurnComplete:
    await session.add_user_message(message)
    ended: TurnComplete = await wait_for_turn(session, turn, 20.0)
    return ended


def _scripted(*script: Any) -> MockProvider:
    return MockProvider(sequences={"test-brain": list(script)})


def _came_back(session: Session) -> list[int]:
    """Which of the turn's tool calls came back unrun for want of a goal, from 1."""
    results = [e for e in session.event_log.all_events if isinstance(e, ToolResult)]
    return [n for n, e in enumerate(results, 1) if NO_GOAL in e.output]


async def test_an_answer_to_the_jobs_question_takes_three_calls(tmp_path: Path) -> None:
    mock = ObedientModel()
    mock.job = Job(work=[write()], final="The header is blue.")
    session = await _chat(tmp_path, mock, ASKED)
    ended = await _tell(session, "Blue.")

    assert mock.did == ["work", "final", "compare"]
    assert _asked(session, COMPARED) <= 1 and _goal(session) == [("closer", None)]
    assert _kinds(session) == ["compared"]
    assert (ended.needs, left_before(ended)) == ([], [("blocked", "Colour of the header")])


@pytest.mark.parametrize("items", [["Header", "Menu", "Footer"], ["Use blue"]])
async def test_a_correction_after_stop_takes_four_calls(tmp_path: Path, items: list[str]) -> None:
    mock = ObedientModel()
    mock.job = Job(items, [write("menu.html"), write("footer.html")], "Both are there, in blue.")
    session = await _chat(tmp_path, mock, STOPPED)
    await _tell(session, "Use blue, not red.")
    assert mock.did == ["work", "work", "final", "compare"]


async def test_back_and_forth_on_one_page_takes_three_calls_each(tmp_path: Path) -> None:
    jobs = [
        ("Build page.html.", Job(["Page"], [write()], "Built.")),
        ("The button is too small.", Job(["Button"], [write(content="b")], "Bigger now.")),
        ("Still too small.", Job(["Button"], [write(content="c")], "Bigger again.")),
        ("Perfect, now check it.", Job(["Check"], [CHECK], "It opens.")),
    ]
    mock = ObedientModel()
    session = await _chat(tmp_path, mock, [], None)
    took: list[int] = []
    for turn, (message, job) in enumerate(jobs, 1):
        mock.job = job
        before = len(mock.did)
        await _tell(session, message, turn)
        took.append(len(mock.did) - before)
    assert took == [7, 3, 3, 3]
    assert _items(session) == [("Page", "done")]


async def test_the_sixth_change_is_asked_for_a_goal_and_a_list(tmp_path: Path) -> None:
    """More than a small follow-up is a job, and is worked as a first one is."""
    pages = [f"{name}.html" for name in ("help", "price", "about", "team", "shop", "news")]
    mock = ObedientModel()
    mock.job = Job(pages, [write(name) for name in pages], "All six are there.")
    session = await _chat(tmp_path, mock, DONE)
    ended = await _tell(session, "Add these six pages.")

    assert _came_back(session) == [6]
    assert mock.did[:7] == [*["work"] * 6, "list and work"]
    assert session.work_goal is not None and session.work_goal != OLD_GOAL
    assert _items(session) == [(name, "done") for name in pages]
    assert _kinds(session)[-2:] == ["review_started", "review_clean"]
    assert ended.outcome == "checked"


LOOK = ("fs_read", {"path": "a.txt"})
COMMANDS = [shell(f"{sys.executable} -c 'print({n})'") for n in range(3)]


@pytest.mark.parametrize(
    ("message", "work", "calls"),
    [
        ("Make the title red.", [write()], 3),
        ("Change three places.", [write(f"{n}.html") for n in range(3)], 5),
        ("Rename it.", [step for n in range(3) for step in (LOOK, write(f"{n}.html"))], 8),
        ("Commit it.", COMMANDS, 5),
    ],
    ids=["one edit", "three edits", "read and edit in three files", "three commands"],
)
async def test_what_a_small_follow_up_costs(
    tmp_path: Path, message: str, work: list[Any], calls: int
) -> None:
    mock = ObedientModel()
    mock.job = Job(["Page"], list(work), "Done as asked.")
    session = await _chat(tmp_path, mock, DONE)
    await _tell(session, message)
    assert _came_back(session) == []
    assert not any("todo list" in note for note in _notes(session))
    assert len(mock.did) == calls


async def test_a_list_without_a_goal_runs_through_to_its_review(tmp_path: Path) -> None:
    """A one-line edit with its look and its tick needs no goal in the round after it."""
    picture = shell(f'{sys.executable} -c \'open("page.png", "w").write("x")\'')
    mock = _scripted(
        _list(("Green headline", "in_progress")),
        _call("fs_write", path="page.html", content="green"),
        batch(picture),
        _call("fs_list", path="."),
        _list(("Green headline", "done")),
        _say("Yes, I looked at the page after the edit.\n\nThe headline is green."),
        _quick(0),
        _say("Goal: met"),
    )
    session = await _chat(tmp_path, mock, DONE)
    ended = await _tell(session, "Make the headline green.")
    assert _came_back(session) == []
    assert not any("goal first" in note or "todo list yet" in note for note in _notes(session))
    assert _kinds(session) == ["review_started", "review_clean"]
    assert ended.outcome == "checked"


async def test_the_first_job_of_a_chat_still_starts_with_its_goal(tmp_path: Path) -> None:
    mock = ObedientModel()
    mock.job = Job(["Page"], [write()], "Built.")
    session = await _chat(tmp_path, mock, [], None)
    await _tell(session, "Build page.html.")
    assert _came_back(session) == [1]


async def test_tests_run_after_two_edits_are_no_third_change(tmp_path: Path) -> None:
    mock = ObedientModel()
    (tmp_path / "test_title.py").write_text("import unittest\n", encoding="utf-8")
    tests = shell(f"{sys.executable} -m unittest test_title")
    mock.job = Job(["Title"], [write(), write("title.css"), tests], "It is red, and tested.")
    session = await _chat(tmp_path, mock, DONE)
    await _tell(session, "Make the title red and run the tests.")
    assert _came_back(session) == []
    assert mock.did == ["work", "work", "work", "final", "compare"]


async def test_several_edits_in_one_reply_are_one_change(tmp_path: Path) -> None:
    edits = batch(*[write(f"{n}.html") for n in range(4)])
    session = await _chat(tmp_path, _scripted(edits, _say("Done."), _say("Goal: met")), DONE)
    await _tell(session, "Make every title red.")
    assert _came_back(session) == [] and (tmp_path / "3.html").exists()


async def test_looking_around_first_brings_no_request_for_a_list(tmp_path: Path) -> None:
    look = _call("fs_read", path="a.txt")
    edit = _call("fs_write", path="page.html", content="x")
    mock = _scripted(look, look, look, look, edit, _say("It is bigger."), _say("Goal: met"))
    session = await _chat(tmp_path, mock, DONE)
    await _tell(session, "The button is too small.")
    assert not any("todo list" in note for note in _notes(session))
    assert _asked(session, COMPARED) <= 1 and _goal(session) == [("closer", None)]


async def test_no_step_is_compared_with_the_goal_of_the_job_before(tmp_path: Path) -> None:
    """``per_change`` asks about each step, and a small follow-up has no goal of its own."""
    edit = _call("fs_write", path="page.html", content="x")
    mock = _scripted(edit, _say("Bigger now."), _say("Goal: met"))
    session = await _chat(tmp_path, mock, DONE, goal_check="per_change")
    await _tell(session, "The button is too small.")
    asked = [e for e in session.event_log.all_events if isinstance(e, GoalCheck)]
    assert [(e.scope, e.answer) for e in asked] == [("goal", "closer")]


async def test_what_a_small_follow_up_missed_still_gets_done(tmp_path: Path) -> None:
    mock = _scripted(
        _call("fs_write", path="title.html", content="x"),
        _say("The title is there."),
        _say("Goal: not met, the subtitle"),
        _call("fs_write", path="subtitle.html", content="x"),
        _say("Now both are there."),
        _say("Goal: met"),
    )
    session = await _chat(tmp_path, mock, DONE)
    ended = await _tell(session, "Add a title and a subtitle.")
    assert _came_back(session) == [] and (tmp_path / "subtitle.html").exists()
    assert ("the subtitle", "done") in _items(session)
    assert ended.outcome != "needs_you"


@pytest.mark.parametrize("settings", [{"enforcement": "end_check"}, {"review": "basic"}])
async def test_the_other_settings_ask_for_no_new_goal_or_list(
    tmp_path: Path, settings: dict[str, Any]
) -> None:
    pages = [f"{n}.html" for n in range(7)]
    mock = ObedientModel()
    mock.job = Job(pages, [write(name) for name in pages], "All are there.")
    session = await _chat(tmp_path, mock, DONE, **settings)
    await _tell(session, "Add these seven pages.")
    assert _came_back(session) == [] and _kinds(session) == []
    assert len(mock.did) == 8


@pytest.mark.parametrize("settings", [{"enforcement": "end_check"}, {"review": "basic"}])
async def test_the_other_settings_ask_the_first_job_for_its_goal(
    tmp_path: Path, settings: dict[str, Any]
) -> None:
    mock = ObedientModel()
    mock.job = Job(["Title"], [write()], "It is red.")
    session = await _chat(tmp_path, mock, [], None, **settings)
    await _tell(session, "Make the title red.")
    assert _came_back(session) == [1]


async def test_a_restart_keeps_the_count_of_changes(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    session.work_goal = OLD_GOAL
    loop = TurnTodoLoop(session, message="Make the title red.")
    loop.change_replies = 5
    session.work_goal = None
    again = TurnTodoLoop(session, place=loop.place())
    assert (again.had_goal, again.change_replies) == (True, 5)
    assert not again.runs_free("fs_write", {"path": "page.html", "content": "x"})


# ── What the reply says by itself ────────────────────────────────────────


@pytest.mark.parametrize(
    ("work", "then", "seed", "goal"),
    [
        ([_call("fs_read", path="a.txt")] * 3, [], STOPPED, None),
        ([_call("fs_read", path="a.txt")] * 3, [], DONE, OLD_GOAL),
        ([_call("fs_write", path="b.html", content="x")], [_quick(0)], STOPPED, OLD_GOAL),
    ],
    ids=["reading beside open steps", "reading after a job", "an edit beside open steps"],
)
async def test_not_met_goes_on_the_list_beside_what_the_chat_has(
    tmp_path: Path,
    work: list[Any],
    then: list[Any],
    seed: list[TaskListItem],
    goal: WorkGoal | None,
) -> None:
    # With steps open from before, the first answer brings the choice which of them counts.
    said = 2 if seed is STOPPED else 1
    mock = _scripted(
        *work,
        _say("Vendors A and B are in."),
        *[_say("Goal: not met, vendor C")] * said,
        *then,
        _list(("vendor C", "done")),
        _say("Yes, I read it again."),
        *[_say("Goal: met")] * 6,
    )
    session = await _chat(tmp_path, mock, seed, goal)
    await _tell(session, "Compare the three vendors.")
    assert ("vendor C", "done") in _items(session)
    assert _goal(session)[0] == ("not_closer", "vendor C")
    assert "older_asked" not in _kinds(session)


async def test_changes_that_never_ran_are_compared_too(tmp_path: Path) -> None:
    """The app wrote the goal, and the agent ended with the work undone."""
    edit = _call("fs_write", path="page.html", content="x")
    mock = _scripted(edit, edit, _say("Later."), _say("It is ready."), *[_say("Goal: met")] * 3)
    session = await _chat(tmp_path, mock, [], None)
    await _tell(session, "Build page.html.")
    assert not (tmp_path / "page.html").exists()
    assert "compared" in _kinds(session)
