"""The goal the app writes (TD-5524) in a chat that has work from before the message.

The goal of an earlier job counts as none for the next one, so a model that never
writes its own gets one from this job's message. It then belongs to this job: a list
the model sends later, a summary, a second try and a restart all keep it, while the
steps from before stay what they were.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.chat_turns import left_before
from tests.test_app_goal import ASKED, _from_app, _goal_events, _offered, _page, _refused
from tests.test_dispatch import make_config, start_loop
from tests.test_goal_end import _shell
from tests.test_plan_and_list import DONE, OLD_GOAL, OPEN, _done, _items, _text
from tests.test_shell_tools import make_shell_dispatcher
from tests.test_todo_loop import _brain, _list, _notes, _say
from tstd.mock import MockProvider, Script
from tstd.protocol import TaskList, TaskListItem, WorkGoal
from tstd.router import TierRouter
from tstd.session import Session
from tstd.task_list import fold_summary, set_task_list
from tstd.todo_loop import FREE_CHANGES, TurnTodoLoop

pytestmark = pytest.mark.goal_gate

MET = [_say("The page is there."), *[_say("Goal: met")] * 5]
DOWN = Script(kind="error", status_code=401, error_code="auth_failed")


def _goals(session: Session) -> list[str | None]:
    """The goal at the head of each list that was logged."""
    lists = [e for e in session.event_log.all_events if isinstance(e, TaskList)]
    return [e.goal.request if e.goal is not None else None for e in lists]


def _free() -> list[Script]:
    return [_page(90 + n) for n in range(FREE_CHANGES)]


async def _chat(
    tmp_path: Path,
    seed: list[TaskListItem],
    message: str,
    brain: list[Script],
    goal: WorkGoal | None = OLD_GOAL,
) -> tuple[Session, MockProvider]:
    """A chat whose earlier job left *seed* and *goal*, in its log too, gets *message*.

    Its first changes run as those of a small follow-up do; *brain* starts with the one
    that is asked for this job's goal.
    """
    session = Session(str(tmp_path))
    await set_task_list(session, list(seed), goal)
    dispatcher = make_shell_dispatcher(tmp_path)
    mock = MockProvider(sequences={"test-brain": [*_free(), *brain]})
    router = TierRouter(lead_turns=80)
    await start_loop(session, router, mock, make_config(), dispatcher.registry, dispatcher)
    await session.add_user_message(message)
    return session, mock


# ── The earlier goal is not this job's ───────────────────────────────────


@pytest.mark.parametrize("seed", [DONE, OPEN], ids=["finished", "still open"])
async def test_the_app_writes_the_next_jobs_goal_from_its_own_message(
    tmp_path: Path, seed: list[TaskListItem]
) -> None:
    script = [*[_page(n) for n in range(6)], *MET]
    session, mock = await _chat(tmp_path, seed, ASKED, script)
    done = await _done(session)
    assert (tmp_path / "index.html").read_text() == "v5\n"
    assert session.work_goal == _from_app(ASKED)
    # Three replies as in a chat's first job, and no fourth.
    assert len(_refused(session)) == 2
    assert _offered(mock)[: FREE_CHANGES + 4] == [*["all"] * (FREE_CHANGES + 2), "list", "all"]
    assert _goal_events(session) == [("goal_set", True)]
    # The steps from before are as they were; an open one is named, and drives nothing.
    assert _items(session) == [(item.content, item.status) for item in seed]
    left = [item.content for item in seed if item.status == "pending"]
    assert (done.needs, left_before(done)) == ([], [("open", text) for text in left])
    assert done.outcome == "unchecked"


async def test_a_goal_alone_from_an_earlier_message_is_not_the_next_jobs(tmp_path: Path) -> None:
    session, mock = await _chat(tmp_path, [], ASKED, [*[_page(n) for n in range(4)], *MET])
    await _done(session)
    assert session.work_goal == _from_app(ASKED)
    assert _offered(mock)[: FREE_CHANGES + 4] == [*["all"] * (FREE_CHANGES + 2), "list", "all"]
    assert not any("The old job" in _text(call) for call in _brain(mock))


async def test_going_on_with_a_goal_alone_keeps_it(tmp_path: Path) -> None:
    session, mock = await _chat(tmp_path, [], "Continue.", [_page(1), *MET])
    await _done(session)
    assert session.work_goal == OLD_GOAL
    assert (tmp_path / "index.html").read_text() == "v1\n"
    assert "list" not in _offered(mock)


# ── The app's goal stays this job's ──────────────────────────────────────


@pytest.mark.parametrize("seed", [[], DONE, OPEN], ids=["no list", "finished", "still open"])
async def test_a_list_sent_after_it_keeps_it(tmp_path: Path, seed: list[TaskListItem]) -> None:
    """The list names no goal, and there is one: the app's."""
    script = [
        *[_page(n) for n in range(3)],
        _list(("Write the page", "in_progress")),
        _page(3),
        _shell("true"),
        _list(("Write the page", "done")),
        _say("Yes, the page opens."),
        _shell("true"),
        *MET,
    ]
    session, _ = await _chat(tmp_path, seed, ASKED, script)
    await _done(session)
    assert (tmp_path / "index.html").read_text() == "v3\n"
    assert len(_refused(session)) == 2
    assert session.work_goal == _from_app(ASKED)
    assert _goal_events(session) == [("goal_set", True)]
    assert set(_goals(session)[1:]) == {ASKED}


@pytest.mark.parametrize("seed", [[], DONE, OPEN], ids=["no list", "finished", "still open"])
async def test_what_a_reply_says_is_missing_goes_under_it(
    tmp_path: Path, seed: list[TaskListItem]
) -> None:
    missing = _say("The hours are not in yet.\n\nGoal: not met, the opening hours")
    script = [
        *[_page(n) for n in range(3)],
        _say("The page is there."),
        # Beside an older step the first answer brings the choice between that and this.
        *[missing] * (2 if seed == OPEN else 1),
        _page(3),
        _shell("true"),
        _list(("the opening hours", "done")),
        _say("Yes, the page opens with them."),
        _shell("true"),
        *MET,
    ]
    session, _ = await _chat(tmp_path, seed, ASKED, script)
    await _done(session)
    assert (tmp_path / "index.html").read_text() == "v3\n"
    assert len(_refused(session)) == 2
    assert set(_goals(session)[1:]) == {ASKED}
    assert ("the opening hours", "pending") in [
        (item.content, item.status)
        for event in session.event_log.all_events
        if isinstance(event, TaskList)
        for item in event.items
    ]


@pytest.mark.parametrize(
    ("message", "ticks"),
    [
        ("The login is anna, with the word that is on the note in the kitchen.", True),
        ("The login is anna, with the word that is on the note in the kitchen.", False),
        ("I have no login yet, use the map of the city on the first page.", False),
        ("Put a map of the city on the first page of it.", False),
    ],
)
async def test_the_apps_step_goes_when_the_agent_ticks_it(
    tmp_path: Path, message: str, ticks: bool
) -> None:
    """The next job ends as met, and the step the app had added for the last one is done when
    the agent says so: that the message names it settles nothing."""
    asks = _say("Goal: needs the user, the login")
    script = [
        *[_page(n) for n in range(3)],
        *[_say("Which login?"), asks, asks],
        *_free(),
        *[_page(n) for n in range(3, 6)],
        *([_say("It is in."), _list(("the login", "done"))] if ticks else []),
    ]
    session, _ = await _chat(tmp_path, [], ASKED, [*script, *MET])
    assert (await _done(session)).outcome == "needs_you"
    assert _items(session) == [("the login", "blocked")]
    await session.add_user_message(message)
    ended = await _done(session, 2)
    assert (ended.outcome, ended.needs) == ("unchecked", [])
    assert _items(session) == [("the login", "done" if ticks else "blocked")]
    assert left_before(ended) == ([] if ticks else [("blocked", "the login")])
    left = f"(The job before it ended with work left: {ASKED})"
    assert session.work_goal == _from_app(f"{message} {left}")


def test_a_summary_has_the_apps_goal_and_not_the_older_steps(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    session.task_list, session.work_goal = list(OPEN), OLD_GOAL
    session.todo_loop = TurnTodoLoop(session, message=ASKED)
    assert "The old job" not in fold_summary(session)
    session.work_goal, session.todo_loop.own_goal = _from_app(ASKED), True
    folded = fold_summary(session)
    assert ASKED in folded and "You kept no task list" in folded
    assert "Footer" not in folded


# ── Trying again, and a restart ──────────────────────────────────────────


@pytest.mark.parametrize("seed", [[], DONE, OPEN], ids=["no list", "finished", "still open"])
@pytest.mark.parametrize("refused", [False, True], ids=["an edit", "a list that is refused"])
async def test_a_failed_turn_tried_again_keeps_the_apps_goal(
    tmp_path: Path, seed: list[TaskListItem], refused: bool
) -> None:
    """The second try is not asked for a goal again, and takes no older step up."""
    third = _list(("Write the page", "blocked")) if refused else _page(2)
    script = [_page(0), _page(1), third, DOWN, _page(3), *MET]
    session, mock = await _chat(tmp_path, seed, ASKED, script)
    assert (await _done(session)).failed
    assert session.work_goal == _from_app(ASKED)
    assert session.retry_turn() is None
    done = await _done(session, 2)
    assert not done.failed
    assert (tmp_path / "index.html").read_text() == "v3\n"
    assert session.work_goal == _from_app(ASKED)
    assert len(_refused(session)) == 2
    assert _offered(mock).count("list") == 1
    assert _items(session) == [(item.content, item.status) for item in seed]
    assert not any("still open" in note for note in _notes(session))


def test_a_first_job_is_not_another_ones_after_a_restart(tmp_path: Path) -> None:
    """The goal the restart finds is the one the app wrote in this turn."""
    session = Session(str(tmp_path))
    loop = TurnTodoLoop(session, message=ASKED)
    session.work_goal, loop.own_goal = _from_app(ASKED), True
    assert not loop.old_job
    assert not TurnTodoLoop(session, message=ASKED, place=loop.place()).old_job


def test_a_restart_during_the_wait_keeps_it(tmp_path: Path) -> None:
    """What the turn keeps while it waits for its model server."""
    session = Session(str(tmp_path))
    session.task_list, session.work_goal = list(OPEN), _from_app(ASKED)
    loop = TurnTodoLoop(session, message=ASKED)
    loop.own_goal = loop.at_limit = True
    again = TurnTodoLoop(session, message=ASKED, place=loop.place())
    assert (again.own_goal, again.at_limit, again.old_job) == (True, True, True)
