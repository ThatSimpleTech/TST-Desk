"""How a job ends: done and checked, done and not checked, or needs you (TD-5521).

Each test runs the real agent loop against the scripted mock provider and
reads the turn's end as the window gets it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import _python, make_shell_dispatcher
from tests.test_stop_check import _boundary
from tstd.alert_text import message_for
from tstd.cli import _visible_event_line
from tstd.cli_turn import _TurnReader as _Reader
from tstd.config import LoopConfig, LoopEnforcement
from tstd.mock import MockProvider, Script
from tstd.protocol import TurnComplete, TurnNeed, TurnOutcome
from tstd.router import TierRouter
from tstd.session import Session
from tstd.turn_outcome import ending_line

GOAL = {"request": "Build the page", "quality": "Loads fast", "check": "Open it"}


def _list(*items: tuple[str, str, str | None]) -> Script:
    tasks = [{"content": c, "status": s, **({"note": n} if n else {})} for c, s, n in items]
    arguments = json.dumps({"goal": GOAL, "tasks": tasks})
    return Script(kind="tool_call", tool_name="task_list", tool_arguments=arguments)


def _call(name: str, **arguments: Any) -> Script:
    return Script(kind="tool_call", tool_name=name, tool_arguments=json.dumps(arguments))


def _say(text: str = "Done.") -> Script:
    return Script(kind="text", content=text)


def _exits(code: int, *flags: str) -> Script:
    return _call("shell", command=" ".join([_python(f"import sys; sys.exit({code})"), *flags]))


def _write(content: str = "x", path: str = "page.py") -> Script:
    return _call("fs_write", path=path, content=content)


async def _end(
    tmp_path: Path,
    script: list[Script],
    *,
    mode: LoopEnforcement = "enforce",
    review_rounds: int = 5,
    scheduled: bool = False,
    checks: list[str] | None = None,
    plan: bool = False,
) -> TurnComplete:
    session = Session(str(tmp_path))
    session.scheduled_run = scheduled
    if checks is not None:
        session.boundary_config = _boundary(*checks, max_retries=0)
    dispatcher = make_shell_dispatcher(tmp_path)
    mock = MockProvider(sequences={"test-brain": script})
    router = TierRouter(lead_turns=80)
    router.set_plan(plan)
    loop = LoopConfig(enforcement=mode, review_rounds=review_rounds)
    config = make_config().model_copy(update={"loop": loop})
    runner = await start_loop(session, router, mock, config, dispatcher.registry, dispatcher)
    await session.add_user_message("Build the page.")
    await wait_for_turn(session, 1)
    await runner.cancel()
    ended = [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]
    return ended[-1]


# ── Needs you ────────────────────────────────────────────────────────────

#: The agent was asked whether the goal is met, and did not say.
UNCLEAR = TurnNeed(kind="unclear", text="The agent did not say whether the goal is met")


async def test_a_job_with_everything_blocked_needs_you(tmp_path: Path) -> None:
    paused = "The desktop is paused"
    script = [
        _list(("Edit the slide", "blocked", paused), ("Export it", "blocked", "No slide yet")),
        *[_say("I could not do any of it.")] * 3,
    ]
    ended = await _end(tmp_path, script)
    assert (ended.outcome, ended.failed) == ("needs_you", False)
    assert ended.needs == [
        TurnNeed(kind="blocked", text="Edit the slide", reason=paused),
        TurnNeed(kind="blocked", text="Export it", reason="No slide yet"),
        UNCLEAR,
    ]


async def test_only_the_blocked_item_is_listed(tmp_path: Path) -> None:
    script = [
        _list(
            ("Header", "in_progress", None),
            ("Footer", "pending", None),
            ("Deploy", "pending", None),
        ),
        _write(),
        _exits(0),
        _list(
            ("Header", "done", None), ("Footer", "done", None), ("Deploy", "blocked", "No login")
        ),
        _say("Yes, the script ran."),
        _exits(0),
        *[_say()] * 3,
    ]
    ended = await _end(tmp_path, script)
    assert ended.outcome == "needs_you"
    assert ended.needs == [TurnNeed(kind="blocked", text="Deploy", reason="No login"), UNCLEAR]


@pytest.mark.parametrize("rounds", [1, 5])
async def test_a_check_that_still_fails_after_the_last_round_needs_you(
    tmp_path: Path, rounds: int
) -> None:
    script = [
        _list(("Header", "in_progress", None)),
        _write(),
        _exits(0),
        _list(("Header", "done", None)),
        _say("Yes, the script ran."),
        # The review round: it edits, and its check fails to the end.
        _write("y"),
        *[_exits(4), _say()] * 6,
    ]
    ended = await _end(tmp_path, script, review_rounds=rounds)
    assert ended.outcome == "needs_you"
    assert [(n.kind, n.reason) for n in ended.needs[:-1]] == [("check", "exited with code 4")]
    assert ended.needs[-1] == UNCLEAR
    assert "sys.exit(4)" in ended.needs[0].text


async def test_rereading_a_document_does_not_settle_a_check_that_failed(tmp_path: Path) -> None:
    script = [
        _list(("Guide", "in_progress", None)),
        _call("fs_write", path="guide.md", content="# Guide"),
        _call("fs_read", path="guide.md"),
        _list(("Guide", "done", None)),
        _say("Yes, I read it again."),
        _call("fs_write", path="guide.md", content="# The guide"),
        *[_exits(3), _call("fs_read", path="guide.md"), _say()] * 6,
    ]
    ended = await _end(tmp_path, script)
    assert ended.outcome == "needs_you"
    assert [(n.kind, n.reason) for n in ended.needs[:-1]] == [("check", "exited with code 3")]
    assert ended.needs[-1] == UNCLEAR


async def test_a_failed_check_of_code_is_not_settled_by_a_document(tmp_path: Path) -> None:
    script = [
        _list(("Header", "in_progress", None)),
        _write(),
        _exits(3),
        _call("fs_write", path="guide.md", content="# Guide"),
        _call("fs_read", path="guide.md"),
        _list(("Header", "done", None)),
        *[_say("All done.")] * 12,
    ]
    ended = await _end(tmp_path, script)
    assert ended.outcome != "checked"


async def test_a_done_check_that_still_fails_needs_you(tmp_path: Path) -> None:
    check = "$ " + _python("import sys; print('2 failed'); sys.exit(1)")
    ended = await _end(tmp_path, [_say()], checks=[check])
    assert (ended.failed, ended.error_code) == (True, "stop_check_failed")
    assert ended.outcome == "needs_you"
    assert ended.needs[0].kind == "check"
    assert "2 failed" in (ended.needs[0].reason or "")


async def test_a_scheduled_job_that_stops_early_ends_with_its_open_items(tmp_path: Path) -> None:
    """Nobody is there to resume it, so it does not pause."""
    script = [_list(("Header", "in_progress", None), ("Footer", "pending", None)), _say(), _say()]
    ended = await _end(tmp_path, script, scheduled=True)
    assert ended.outcome == "needs_you"
    assert [(n.kind, n.text) for n in ended.needs] == [("open", "Header"), ("open", "Footer")]


# ── Done ─────────────────────────────────────────────────────────────────


async def test_a_job_whose_last_check_passed_is_done_and_checked(tmp_path: Path) -> None:
    script = [
        _list(("Header", "in_progress", None)),
        _write(),
        _exits(0),
        _list(("Header", "done", None)),
        _say("Yes, the script ran."),
        _exits(0),
        *[_say("Goal: met")] * 3,
    ]
    ended = await _end(tmp_path, script)
    assert (ended.outcome, ended.needs) == ("checked", [])


async def test_a_script_written_to_scratch_after_the_check_leaves_it_standing(
    tmp_path: Path,
) -> None:
    script = [
        _list(("Header", "in_progress", None)),
        _write(),
        _exits(0),
        _list(("Header", "done", None)),
        _say("Yes, the script ran."),
        _exits(0),
        _call("fs_write", path=".tst/scratch/chat/notes.txt", content="passed"),
        *[_say("Goal: met")] * 3,
    ]
    ended = await _end(tmp_path, script)
    assert (ended.outcome, ended.needs) == ("checked", [])


@pytest.mark.goal_gate
async def test_a_goal_question_nobody_answered_is_not_checked(tmp_path: Path) -> None:
    script = [
        _list(("Header", "in_progress", None)),
        _write(),
        _exits(0),
        _list(("Header", "done", None)),
        *[_say("All done.")] * 3,
        _exits(0),
        *[_say("All done.")] * 3,
    ]
    ended = await _end(tmp_path, script)
    assert (ended.outcome, ended.needs) == ("unchecked", [UNCLEAR])


async def test_a_done_check_that_passed_checks_the_job(tmp_path: Path) -> None:
    ended = await _end(tmp_path, [_say()], checks=["$ " + _python("pass")])
    assert ended.outcome == "checked"


@pytest.mark.parametrize(
    ("script", "changed"),
    [
        ([_write(), _say(), _say()], []),
        ([_exits(0), _write(), _say(), _say()], [("changed", "page.py")]),
        ([_list(("Read up on it", "done", None)), _say(), _say(), _say()], []),
    ],
    ids=["no-check", "changed-after-its-check", "list-with-no-check"],
)
async def test_a_job_nothing_checked_is_done_not_checked(
    tmp_path: Path, script: list[Script], changed: list[tuple[str, str]]
) -> None:
    ended = await _end(tmp_path, script, mode="off")
    assert ended.outcome == "unchecked"
    assert [(need.kind, need.text) for need in ended.needs] == changed


async def test_the_last_round_allowed_that_still_edits_is_not_checked(tmp_path: Path) -> None:
    script = [
        _list(("Header", "in_progress", None)),
        _write(),
        _exits(0),
        _list(("Header", "done", None)),
        _say("Yes, the script ran."),
        _exits(0),
        _write("y"),
        *[_say("Done.\n\nGoal: met")] * 3,
    ]
    ended = await _end(tmp_path, script, review_rounds=1)
    assert ended.outcome == "unchecked"


# ── No job ───────────────────────────────────────────────────────────────


async def test_a_question_and_its_answer_have_no_outcome(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a")
    script = [_call("fs_read", path="a.txt"), _say("It says a.")]
    ended = await _end(tmp_path, script)
    assert (ended.outcome, ended.needs) == (None, [])


async def test_a_plan_has_no_outcome(tmp_path: Path) -> None:
    ended = await _end(tmp_path, [_say("Here is the plan.")], plan=True, checks=["$ false"])
    assert ended.outcome is None


def test_the_ending_in_one_line() -> None:
    assert ending_line("checked", []) == "Done and checked"
    assert ending_line("unchecked", []) == "Done, not checked"
    failed = [{"kind": "unsettled", "text": "pytest -q", "reason": "exited with code 1"}]
    assert ending_line("unchecked", failed) == (
        "Done, not checked: has not passed: pytest -q (exited with code 1)"
    )
    left = [
        {"kind": "blocked", "text": "Deploy", "reason": "No login"},
        {"kind": "open", "text": "Footer", "reason": None},
        {"kind": "check", "text": "pytest -q", "reason": "E  assert 1\n2 failed"},
        {"kind": "goal", "text": "None was written", "reason": None},
    ]
    assert ending_line("needs_you", left) == (
        "Needs you: check still fails: pytest -q (2 failed); "
        "blocked: Deploy (No login); not done: Footer; no goal: None was written"
    )
    short = [{"kind": "short", "text": "Footer", "reason": "Fell short: no phone number"}]
    assert ending_line("unchecked", short) == (
        "Done, not checked: left as done: Footer (Fell short: no phone number)"
    )
    assert ending_line(None, []) is None


def test_a_long_list_is_counted_after_the_first_five() -> None:
    needs = [{"kind": "open", "text": f"Item {n}", "reason": None} for n in range(1, 8)]
    line = ending_line("needs_you", needs) or ""
    assert line.endswith("not done: Item 5; and 2 more")


def test_what_an_earlier_job_left_comes_after_the_ending() -> None:
    """The same check fails for this job, or is only named once more: the line tells which."""
    red = [{"kind": "unsettled", "text": "npm test", "reason": "exited with code 1"}]
    old = [{"kind": "unsettled", "text": "npm run lint", "reason": "gave no result"}, *red]
    assert ending_line("checked", [], old) == (
        "Done and checked. From before: npm test has not passed (exited with code 1); "
        "npm run lint has not passed (gave no result)."
    )
    assert ending_line("unchecked", red, old[:1]) == (
        "Done, not checked: has not passed: npm test (exited with code 1). "
        "From before: npm run lint has not passed (gave no result)."
    )


NOT_RUN = "Not run: npm run deploy"


def test_what_never_ran_is_said_with_and_without_an_ending() -> None:
    red = [{"kind": "unsettled", "text": "npm test", "reason": None}]
    assert ending_line(None, [], [], NOT_RUN) == NOT_RUN
    assert ending_line("unchecked", [], [], NOT_RUN) == f"Done, not checked. {NOT_RUN}"
    assert ending_line("checked", [], red, NOT_RUN) == (
        f"Done and checked. From before: npm test has not passed. {NOT_RUN}"
    )


# ── Where it is said ─────────────────────────────────────────────────────


def _ended(outcome: TurnOutcome | None) -> TurnComplete:
    needs = [TurnNeed(kind="blocked", text="Deploy", reason="No login")]
    return TurnComplete(
        session_id="s1",
        tokens=1,
        cost=0,
        tier="brain",
        duration=0.1,
        outcome=outcome,
        needs=needs if outcome == "needs_you" else [],
        seq=1,
    )


ENDINGS: list[tuple[TurnOutcome, str]] = [
    ("checked", "Done and checked"),
    ("unchecked", "Done, not checked"),
    ("needs_you", "Needs you: blocked: Deploy (No login)"),
]


@pytest.mark.parametrize(("outcome", "line"), ENDINGS)
async def test_the_alert_and_the_command_line_say_it(
    outcome: TurnOutcome, line: str, capsys: pytest.CaptureFixture[str]
) -> None:
    event = _ended(outcome)
    assert message_for(event) == line
    assert _visible_event_line(event.model_dump()) == line

    text = _Reader(session_id="s1", output="text", ours=True, content=None)
    done = await text.feed(None, event.model_dump())
    printed = capsys.readouterr()
    assert (printed.out, printed.err.strip()) == ("", line)
    assert done is not None
    assert done.exit_code == 0
    assert done.as_json()["outcome"] == outcome
    assert done.as_json()["needs"] == [n.model_dump() for n in event.needs]


async def test_what_is_from_before_is_in_the_alert_and_on_the_command_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = [TurnNeed(kind="unsettled", text="npm test", reason="exited with code 1")]
    event = _ended("checked").model_copy(update={"before": before})
    line = "Done and checked. From before: npm test has not passed (exited with code 1)."
    assert message_for(event) == line
    assert _visible_event_line(event.model_dump()) == line
    text = _Reader(session_id="s1", output="text", ours=True, content=None)
    done = await text.feed(None, event.model_dump())
    assert capsys.readouterr().err.strip() == line
    assert done is not None
    assert done.as_json()["before"] == [need.model_dump() for need in before]


async def test_the_alert_and_the_command_line_say_what_never_ran(
    capsys: pytest.CaptureFixture[str],
) -> None:
    event = _ended(None).model_copy(update={"not_run": NOT_RUN})
    assert message_for(event) == NOT_RUN
    done_job = _ended("checked").model_copy(update={"not_run": NOT_RUN})
    assert message_for(done_job) == f"Done and checked. {NOT_RUN}"
    assert _visible_event_line(event.model_dump()) == NOT_RUN
    text = _Reader(session_id="s1", output="text", ours=True, content=None)
    done = await text.feed(None, event.model_dump())
    assert capsys.readouterr().err.strip() == NOT_RUN
    assert done is not None
    assert done.exit_code == 0
    assert (done.as_json()["outcome"], done.as_json()["not_run"]) == (None, NOT_RUN)


def test_a_turn_that_was_no_job_is_said_as_before() -> None:
    assert message_for(_ended(None)) == "Turn complete: The agent finished a turn"
    assert _visible_event_line(_ended(None).model_dump()) == "turn complete"
