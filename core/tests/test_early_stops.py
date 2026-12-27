"""Ways a chat stopped early, played with a scripted model.

Each script gives the words such a chat ends with, and then what a model does once
the app has answered them. The turn used to end at those words.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.chat_turns import left_before
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_goal_end import (
    GO_AHEAD,
    MET,
    PLAN,
    _approve,
    _asked,
    _done,
    _goal,
    _items,
    _lists,
    _marked,
    _needs,
    _run,
    _write,
)
from tests.test_shell_tools import make_shell_dispatcher
from tests.test_todo_loop import _brain, _call, _kinds, _notes, _quick, _say
from tstd.compaction_text import FOLD_HEADER
from tstd.config import CompactionConfig
from tstd.mock import MockProvider
from tstd.protocol import TaskListItem
from tstd.provider import content_as_text
from tstd.router import TierRouter
from tstd.session import Session

ON = "Plan mode is on"
LEFT = [TaskListItem(content="Write test.html", status="pending")]

#: An approved plan, a list that only checked it, and a wait for an approval already given.
WAITS_FOR_A_GO_AHEAD = (
    "The plan's steps are the right ones.\n\n"
    "**Done**\n- Checked every step against the files\n\n"
    "**Not done**\n- The revised plan is not implemented\n\n"
    "Waiting for your go-ahead for the first item."
)
#: Every item ticked, and six points of the request named as open.
NAMES_SIX_POINTS = (
    "The page is up.\n\n**Not done / open:**\n"
    "- test.html is not written\n- no footer\n- no contact form\n- no icon\n"
    "- not tried on a phone\n- no way to sign in to the web host"
)


async def test_an_approved_plan_is_carried_out_after_a_fold(tmp_path: Path) -> None:
    """It asked for the approval again after the fold, and then waited for it."""
    session = Session(str(tmp_path))
    dispatcher = make_shell_dispatcher(tmp_path)
    for n in range(14):
        (tmp_path / f"part{n}.txt").write_text(f"part {n} " * 3000)
    checked = ("Check that the steps are right", "done")
    script = [
        _call("exit_plan_mode", plan=PLAN),
        *[_call("fs_read", path=f"part{n}.txt") for n in range(14)],
        _call("exit_plan_mode", plan=PLAN),
        _marked(checked),
        _say(WAITS_FOR_A_GO_AHEAD),
        _quick(0),
        _say(f"{WAITS_FOR_A_GO_AHEAD}\n\nGoal: needs the user, your go-ahead for the first item"),
        _write(),
        _write("test.html"),
        _quick(0),
        _marked(checked, ("Carry out the plan", "done")),
        _say("Carried out."),
        _quick(0),
        _say(MET),
    ]
    mock = MockProvider(sequences={"test-brain": script})
    router = TierRouter(lead_turns=80)
    router.set_plan(True)
    folds = CompactionConfig(fold_at_tokens=20_000)
    config = make_config().model_copy(update={"compaction": folds})
    await start_loop(session, router, mock, config, dispatcher.registry, dispatcher)
    await session.add_user_message("Are these next steps right? Please look them over.")
    await _approve(session)
    ended = await wait_for_turn(session, 1, 30.0)

    requests = [
        "\n".join(content_as_text(m.content) for m in call.messages) for call in _brain(mock)
    ]
    folded = [text for text in requests if FOLD_HEADER in text]
    assert folded, "the script must be long enough to fold"
    assert not any(ON in text for text in requests[1:])
    assert "Plan mode is off." in folded[0]
    assert "The user has approved the plan already" in requests[16]
    assert _asked(session, GO_AHEAD) == 1
    assert (tmp_path / "test.html").exists()
    assert ended.outcome == "checked"
    assert not session.plan_open
    assert len(requests) == len(script)


async def test_the_open_points_a_reply_names_are_worked(tmp_path: Path) -> None:
    sign_in = ("Sign in to the web host", "blocked", "only the user has the login")
    script = [
        _write(),
        _marked(("Write page.html", "done")),
        _say(NAMES_SIX_POINTS),
        _quick(0),
        _say(f"{NAMES_SIX_POINTS}\n\nGoal: met"),
        _marked(("Write page.html", "done"), ("Write test.html", "in_progress"), sign_in),
        _write("test.html"),
        _marked(("Write page.html", "done"), ("Write test.html", "done"), sign_in),
        _say("test.html is written."),
        _quick(0),
        _say("All but the sign-in.\n\nGoal: needs the user, the login for the web host"),
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    assert _asked(session, "says the goal is met and also says") == 1
    assert (tmp_path / "test.html").exists()
    assert (ended.outcome, _needs(ended)) == ("needs_you", [("blocked", "Sign in to the web host")])
    assert len(_brain(mock)) == len(script)


async def test_a_weak_model_that_repeats_the_same_words_does_not_end_as_done(
    tmp_path: Path,
) -> None:
    script = [
        _write(),
        _marked(("Write page.html", "done")),
        _say(NAMES_SIX_POINTS),
        _quick(0),
        *[_say(NAMES_SIX_POINTS)] * 8,
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)
    [(kind, named)] = _needs(ended)
    assert (ended.outcome, kind) == ("needs_you", "open")
    assert "test.html is not written" in named and "no footer" in named
    assert "paused" not in _kinds(session)
    # Twice for the line and once for the part it names, and no more rounds.
    assert len(_brain(mock)) == 8


async def test_open_steps_left_out_of_a_new_list_are_worked(tmp_path: Path) -> None:
    script = [
        _marked(
            ("Score", "done"), ("Run the first test", "pending"), ("Run the second", "pending")
        ),
        _marked(("Check the plan", "done")),
        _say("Checked."),
        _write(),
        _marked(
            ("Score", "done"),
            ("Check the plan", "done"),
            ("Run the first test", "done"),
            ("Run the second", "dropped", "the first one covers it"),
        ),
        _say("Both are closed."),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script, "Carry out the approved plan.")
    ended = await _done(session)
    assert _kinds(session)[0] == "sent_back"
    assert ("Run the first test", "pending") in [
        (item.content, item.status) for item in _lists(session)[1].items
    ]
    assert (ended.outcome, _needs(ended)) == ("checked", [("dropped", "Run the second")])
    assert len(_brain(mock)) == len(script)


@pytest.mark.parametrize(
    ("message", "first"),
    [
        ("continue", "sent_back"),
        ("Why did you stop? Keep going.", "older_asked"),
        ("Go ahead.", "older_asked"),
    ],
)
async def test_a_promise_does_not_end_the_work_the_person_asked_to_go_on_with(
    tmp_path: Path, message: str, first: str
) -> None:
    script = [
        _say("Next I will write test.html."),
        _write("test.html"),
        _quick(0),
        _marked(("Write test.html", "done")),
        _say("Written."),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script, message, seed=LEFT)
    ended = await _done(session)
    assert _kinds(session)[0] == first
    assert (tmp_path / "test.html").exists()
    assert ended.outcome == "checked" and _goal(session)[-1] == ("closer", None)
    assert len(_brain(mock)) == len(script)


async def test_another_job_leaves_the_older_step_on_the_list_and_says_so(tmp_path: Path) -> None:
    goal = {"request": "A settings page", "quality": "it opens", "check": "open it"}
    tasks = [{"content": "Write settings.html", "status": "done"}]
    script = [
        _call("task_list", tasks=tasks, goal=goal),
        _write("settings.html"),
        _say("The settings page is there."),
        _quick(0),
        _say("The settings page is there. test.html is still open from before.\n\nGoal: met"),
    ]
    session, mock = await _run(tmp_path, script, "Build a settings page.", seed=LEFT)
    ended = await _done(session)
    assert "Still open from before the user's message" in "\n".join(_notes(session))
    assert session.work_goal is not None and session.work_goal.request == "A settings page"
    assert ("Write test.html", "pending") in _items(session)
    assert (ended.outcome, _needs(ended)) == ("checked", [])
    assert left_before(ended) == [("open", "Write test.html")]
    assert len(_brain(mock)) == len(script)
