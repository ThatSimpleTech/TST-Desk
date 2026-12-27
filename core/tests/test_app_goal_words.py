"""What the goal the app writes quotes when there is more than fits (TD-5524).

The goal holds 600 characters. The message that says what to do now comes before
what was said earlier, and comments on lines are quoted by themselves.
"""

from __future__ import annotations

from typing import Any

import pytest

from tstd.app_goal import REQUEST_MAX_CHARS, app_goal
from tstd.goal_end import NO_ANSWER
from tstd.protocol import (
    DaemonEvent,
    LineCommentAnchor,
    TodoLoop,
    TurnComplete,
    TurnNeed,
    UserTurn,
    WorkGoal,
)

QUESTION = (
    "Before we begin, can you explain how the numbers of the {} hang together, which of "
    "them come from the till and which are typed by hand, and why the two do not agree "
    "at the end of a month with a holiday in it?"
)
QUESTIONS = [QUESTION.format(what) for what in ("invoice", "stock list", "wage sheet")]
JOB = "Write the total with the tax in reports/october-total.md, and the days it is about."


def _said(*messages: str) -> list[DaemonEvent]:
    return [UserTurn(session_id="s", turn_id="t", content=m, seq=1) for m in messages]


def _asked(events: list[DaemonEvent]) -> str:
    start = [e.content for e in events if isinstance(e, UserTurn)][-1]
    goal = app_goal(start, [], events)
    assert goal is not None
    assert len(goal.request) <= REQUEST_MAX_CHARS
    return goal.request


# ── Older messages are cut first ─────────────────────────────────────────


def test_questions_asked_before_do_not_push_out_the_request() -> None:
    request = _asked(_said(*QUESTIONS, JOB))
    assert request.endswith(f" {JOB}")
    assert request.startswith("Before we begin, can you explain")
    assert " … " in request


def test_a_yes_after_the_request_does_not_take_its_place() -> None:
    request = _asked(_said(*QUESTIONS, JOB, "Yes"))
    assert request.endswith(f" {JOB} Yes")


def test_a_request_that_fills_the_goal_stands_alone() -> None:
    long = "Rename every column of data/2026/october.csv to its Spanish name. " * 9
    request = _asked(_said("What is in this folder?", long.strip()))
    assert request == long.strip()


def test_a_request_too_long_by_itself_keeps_both_its_ends() -> None:
    long = (
        f"Rename the columns of october.csv. {'And then the next one. ' * 60}Save it as names.md."
    )
    request = _asked(_said(*QUESTIONS, long))
    assert request.startswith("Rename the columns of october.csv.")
    assert request.endswith("Save it as names.md.")


def test_what_fits_is_not_cut() -> None:
    assert _asked(_said("What is in this folder?", JOB)) == f"What is in this folder? {JOB}"


# ── Comments on lines ────────────────────────────────────────────────────


def _commented(*comments: tuple[str, int, str]) -> UserTurn:
    """The message the window sends for comments: its own sentence, then the code."""
    anchors = [
        LineCommentAnchor(id=f"c{n}", path=path, start_line=line, end_line=line, body=body)
        for n, (path, line, body) in enumerate(comments)
    ]
    code = "\n".join(f"{line}: total = total + price * {line}" for line in range(1, 60))
    text = f"I left comments on the changes.\n\n```\n{code}\n```\n{comments[0][2]}"
    return UserTurn(session_id="s", turn_id="t", content=text, line_comments=anchors, seq=1)


def test_comments_are_quoted_with_their_files_and_not_the_code() -> None:
    turn = _commented(
        ("/work/shop/cart.py", 12, "Round each line to the cent."),
        ("/work/shop/tax.py", 3, "This is\nthe old rate"),
    )
    assert _asked([turn]) == (
        "cart.py, line 12: Round each line to the cent. tax.py, line 3: This is the old rate"
    )


def test_comments_after_questions_stay_whole() -> None:
    turn = _commented(("/work/shop/cart.py", 12, "Round each line to the cent."))
    request = _asked([*_said(*QUESTIONS), turn])
    assert request.endswith(" cart.py, line 12: Round each line to the cent.")


# ── The job before it ended with work left ───────────────────────────────


def _job_left(quoted: str) -> list[DaemonEvent]:
    """A job that ended with a check that failed; its goal quoted *quoted*."""
    goal = WorkGoal(request=quoted, quality="It is all there.", check="Run the tests.")
    needs = [TurnNeed(kind="check", text="npm test", reason="exited with code 1")]
    return [
        *_said(quoted),
        TodoLoop(session_id="s", kind="goal_set", goal=goal, seq=1),
        TurnComplete(
            session_id="s",
            turn_id="t",
            outcome="needs_you",
            needs=needs,
            tokens=0,
            cost=0.0,
            tier="brain",
            duration=0.0,
            seq=1,
        ),
    ]


def test_the_last_job_follows_in_at_most_200_characters() -> None:
    before = "Fix the cart. " + "It adds the tax twice when a line is free. " * 9
    request = _asked([*_job_left(before.strip()), *_said(JOB)])
    words, _, tail = request.partition(" (The job before it ")
    assert words == JOB
    quoted = tail.removeprefix("ended with work left: ").removesuffix(")")
    assert 150 < len(quoted) <= 200
    assert before.startswith(quoted)


def test_questions_are_cut_before_the_last_job_is() -> None:
    request = _asked([*_job_left("Fix the cart."), *_said(*QUESTIONS, JOB)])
    assert request.endswith(f" {JOB} (The job before it ended with work left: Fix the cart.)")


def _long(times: int) -> str:
    then = "And then the next one. " * times
    return f"Rename the columns of october.csv. {then}Save it as names.md."


def test_the_last_job_is_cut_before_the_newest_message_is() -> None:
    long = _long(17)
    before = "Fix the cart. " + "It adds the tax twice when a line is free. " * 9
    request = _asked([*_job_left(before.strip()), *_said(long)])
    assert len(long) > 400
    assert request.startswith(f"{long} (The job before it ended with work left: Fix the cart. It")
    assert 550 < len(request) <= 600


def test_a_message_that_fills_the_goal_is_not_cut_for_the_last_job() -> None:
    long = _long(23)
    before = "Fix the cart. " + "It adds the tax twice when a line is free. " * 9
    assert 570 < len(long) < 600
    assert _asked([*_job_left(before.strip()), *_said(long)]) == long


def test_a_job_that_left_nothing_is_not_named() -> None:
    done = _job_left("Fix the cart.")
    ended = done[-1]
    assert isinstance(ended, TurnComplete)
    done[-1] = ended.model_copy(update={"outcome": "checked", "needs": []})
    assert _asked([*done, *_said(JOB)]) == JOB


@pytest.mark.parametrize(
    ("need", "named"),
    [
        ({"kind": "open", "text": "Write the menu"}, True),
        ({"kind": "left", "text": "Write the menu"}, True),
        ({"kind": "unclear", "text": "the opening hours"}, True),
        ({"kind": "unclear", "text": NO_ANSWER}, False),
        ({"kind": "dropped", "text": "Write the menu"}, False),
        ({"kind": "changed", "text": "menu.md"}, False),
    ],
    ids=["open", "left", "missing", "no answer", "dropped", "changed"],
)
def test_only_work_of_its_own_names_the_job_before(need: dict[str, Any], named: bool) -> None:
    job = _job_left("Fix the cart.")
    ended = job[-1]
    assert isinstance(ended, TurnComplete)
    job[-1] = ended.model_copy(update={"outcome": "unchecked", "needs": [TurnNeed(**need)]})
    left = " (The job before it ended with work left: Fix the cart.)" if named else ""
    assert _asked([*job, *_said(JOB)]) == JOB + left
