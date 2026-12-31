"""Charter runs get the goal, list and review rounds of a chat (TD-5604, Wave 5a)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_autonomy_loop import _wire_autonomy, make_charter
from tests.test_cap_enforcement import wait_for_state
from tests.test_dispatch import make_config, start_loop
from tstd.app_goal import APP_QUALITY, charter_goal
from tstd.autonomy.dod import DodItemResult, DodPoll
from tstd.autonomy.kept import KeptRun
from tstd.autonomy.runner import DOD_MET, PRIVATE_NOTE_PREFIX, advance_autonomy, first_prompt
from tstd.chat_history_rows import typed_text
from tstd.loop import _nobody_can_resume, _watches_repeats
from tstd.mock import MockProvider, Script
from tstd.protocol import (
    AssistantDelta,
    AssistantReasoning,
    AutonomySummary,
    TodoLoop,
    TurnComplete,
    UserTurn,
)
from tstd.provider import content_as_text
from tstd.router import TierRouter
from tstd.session import Session
from tstd.stop_check import TurnStopCheck
from tstd.todo_loop import TurnTodoLoop
from tstd.tools import ToolDispatcher, create_registry, register_builtin_handlers
from tstd.turn_owner import owns_request

pytestmark = pytest.mark.goal_gate


def _call(tool: str, **arguments: object) -> Script:
    return Script(kind="tool_call", tool_name=tool, tool_arguments=json.dumps(arguments))


def _say(text: str) -> Script:
    return Script(kind="stream", content=text)


def _dispatcher(session: Session) -> tuple[Any, ToolDispatcher]:
    registry = create_registry()
    dispatcher = ToolDispatcher(registry)
    dispatcher.autonomy_fn = lambda: session.autonomy
    register_builtin_handlers(dispatcher)
    return registry, dispatcher


def _task_list(*items: tuple[str, str]) -> Script:
    return _call(
        "task_list",
        tasks=[{"content": content, "status": status} for content, status in items],
    )


def test_charter_goal_uses_objective_and_dod() -> None:
    charter = make_charter(
        definition_of_done=["report.txt exists", "$ pytest -q"],
    )
    goal = charter_goal(charter)
    assert goal.request == charter.objective
    assert goal.quality == APP_QUALITY
    assert goal.check == "report.txt exists; $ pytest -q"

    long_charter = make_charter(
        definition_of_done=["item " + "x" * 700],
    ).model_copy(update={"objective": "Build " + "y" * 700})
    clipped = charter_goal(long_charter)
    assert 1 <= len(clipped.request) <= 600
    assert 1 <= len(clipped.check) <= 600


async def test_charter_run_writes_goal_runs_list_and_review_with_quiet_reply(
    tmp_path: Path,
) -> None:
    """App writes charter goal; list, item check, review round 1 and quiet reply run."""
    session = Session(str(tmp_path))
    charter = make_charter(
        max_iterations=20,
        definition_of_done=["report.txt exists", "tests pass"],
        allowed_commands=["test", "echo"],
    )
    _wire_autonomy(session, charter)
    assert owns_request(session) is True
    assert _nobody_can_resume(session) is True
    assert _watches_repeats(session) is False
    assert TurnStopCheck(session, None, None).items() == []

    async def _poll() -> DodPoll:
        there = (tmp_path / "report.txt").exists()
        return DodPoll(
            (
                DodItemResult("report.txt exists", there, "", "worker"),
                DodItemResult("tests pass", there, "", "worker"),
            )
        )

    session.dod_poller = _poll
    registry, dispatcher = _dispatcher(session)
    mock = MockProvider(
        sequences={
            "test-brain": [
                # No goal argument needed: the app already wrote the goal from the charter.
                _task_list(("Write report.txt", "in_progress"), ("Check report.txt", "pending")),
                _call("fs_write", path="report.txt", content="ready\n"),
                _call("fs_read", path="report.txt"),
                _task_list(("Write report.txt", "done"), ("Check report.txt", "done")),
                _say("Yes, read report.txt back.\n\nreport.txt is written and checked."),
                # Review round 1: verify without editing and confirm Goal: met.
                _call("fs_read", path="report.txt"),
                _say("Goal: met"),
            ]
        }
    )
    await start_loop(session, TierRouter(lead_turns=99), mock, make_config(), registry, dispatcher)
    await session.add_user_message(first_prompt(charter))
    await wait_for_state(session, "complete")

    events = session.event_log.all_events
    loop_events = [e for e in events if isinstance(e, TodoLoop)]
    assert any(
        e.kind == "goal_set"
        and e.by_app
        and e.goal is not None
        and e.goal.request == charter.objective
        and e.goal.check == "report.txt exists; tests pass"
        for e in loop_events
    )
    assert any(
        e.kind == "review_started" and e.round == 1 and e.round_limit == 5 for e in loop_events
    )
    assert any(e.kind == "review_clean" and e.round == 1 for e in loop_events)

    # TD-5607: app-directed answers stay out of visible chat and land in thinking (for_app).
    shown = "".join(e.delta for e in events if isinstance(e, AssistantDelta))
    assert "report.txt is written and checked." in shown
    assert "Goal: met" not in shown
    assert "Yes, read report.txt back." not in shown
    for_app = "".join(e.delta for e in events if isinstance(e, AssistantReasoning) and e.for_app)
    assert "Yes, read report.txt back." in for_app

    completes = [e for e in events if isinstance(e, TurnComplete)]
    assert len(completes) == 1 and completes[0].card is not None
    assert session.autonomy_stop_reason == DOD_MET
    assert any(isinstance(e, AutonomySummary) and e.reason == DOD_MET for e in events)


async def test_review_rounds_count_for_the_whole_run_across_three_turns(tmp_path: Path) -> None:
    """Five review rounds stay five across three turns; red DoD items reach the agent privately."""
    session = Session(str(tmp_path))
    charter = make_charter(
        max_iterations=50,
        definition_of_done=["c.txt exists"],
        allowed_commands=["echo"],
    )
    _wire_autonomy(session, charter)

    polls = 0

    async def _poll() -> DodPoll:
        nonlocal polls
        polls += 1
        # Turn 1 and Turn 2 stay RED; Turn 3 turns GREEN once c.txt exists.
        green = polls >= 3 and (tmp_path / "c.txt").exists()
        return DodPoll((DodItemResult("c.txt exists", green, "RED", "worker"),))

    session.dod_poller = _poll
    registry, dispatcher = _dispatcher(session)
    mock = MockProvider(
        sequences={
            "test-brain": [
                # Turn 1: write list, write a.txt, review round 1 edits a.txt, round 2 clean.
                _task_list(("Step A", "in_progress"), ("Step B", "pending")),
                _call("fs_write", path="a.txt", content="v1\n"),
                _call("fs_read", path="a.txt"),
                _task_list(("Step A", "done"), ("Step B", "done")),
                _say("Yes, checked a.txt.\n\nFirst draft ready."),
                # Round 1: edits a.txt -> triggers round 2.
                _call("fs_write", path="a.txt", content="v2\n"),
                _call("fs_read", path="a.txt"),
                _say("Refined a.txt."),
                # Round 2: checks without editing -> clean end of Turn 1.
                _call("fs_read", path="a.txt"),
                _say("Goal: met"),
                # Turn 2 (goes_on): edits b.txt -> starts round 3, edits b.txt -> starts round 4,
                # checks without editing -> clean end of Turn 2.
                _call("fs_write", path="b.txt", content="b1\n"),
                _call("fs_read", path="b.txt"),
                _say("Added b.txt."),
                # Round 3: edits b.txt -> triggers round 4.
                _call("fs_write", path="b.txt", content="b2\n"),
                _call("fs_read", path="b.txt"),
                _say("Refined b.txt."),
                # Round 4: checks without editing -> clean end of Turn 2.
                _call("fs_read", path="b.txt"),
                _say("Goal: met"),
                # Turn 3 (goes_on): edits c.txt -> starts round 5, edits c.txt in round 5 ->
                # hits review_limit (no round 6!).
                _call("fs_write", path="c.txt", content="c1\n"),
                _call("fs_read", path="c.txt"),
                _say("Added c.txt."),
                # Round 5: edits c.txt -> at limit, settles goal and ends Turn 3 without round 6.
                _call("fs_write", path="c.txt", content="c2\n"),
                _call("fs_read", path="c.txt"),
                _say("Goal: met"),
            ]
        }
    )
    await start_loop(session, TierRouter(lead_turns=99), mock, make_config(), registry, dispatcher)
    await session.add_user_message(first_prompt(charter))
    await wait_for_state(session, "complete")

    events = session.event_log.all_events
    started = [e.round for e in events if isinstance(e, TodoLoop) and e.kind == "review_started"]
    assert started == [1, 2, 3, 4, 5]
    limits = [e for e in events if isinstance(e, TodoLoop) and e.kind == "review_limit"]
    assert len(limits) == 1 and limits[0].round == 5 and limits[0].round_limit == 5
    assert session.autonomy_review_rounds == 5
    assert session.autonomy_turns == 3
    assert session.autonomy_stop_reason == DOD_MET

    # Continued turns never showed red DoD items in visible UserTurn display,
    # but did pass them privately in provider messages.
    user_turns = [e for e in events if isinstance(e, UserTurn)]
    assert len(user_turns) == 3
    assert all("Not met yet" not in u.content for u in user_turns[1:])
    continued_prompts = [
        content_as_text(m.content)
        for call in mock.calls
        for m in call.messages
        if m.role == "user" and PRIVATE_NOTE_PREFIX in content_as_text(m.content)
    ]
    assert any("c.txt exists" in text for text in continued_prompts)


async def test_continue_prompt_puts_red_dod_items_only_in_private_note(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    _wire_autonomy(session, make_charter(max_iterations=10))

    async def _poll() -> DodPoll:
        return DodPoll(
            (
                DodItemResult("docs updated", True, "GREEN", "worker"),
                DodItemResult("csv parser handles quotes", False, "RED", "worker"),
                DodItemResult("$ pytest -q", False, "1 failed in test_csv.py", "shell"),
                DodItemResult("manual check", False, "no worker", "worker", decided=False),
            )
        )

    session.dod_poller = _poll
    assert await advance_autonomy(session) is True
    step = session._user_message_queue.get_nowait()
    assert "csv parser handles quotes" in step.provider
    assert "$ pytest -q" in step.provider
    assert "1 failed in test_csv.py" in step.provider
    assert "docs updated" not in step.provider
    assert "manual check" not in step.provider
    # Nothing of the check judgment stands in display or rebuilt chat history.
    assert "csv parser handles quotes" not in step.display
    assert "1 failed in test_csv.py" not in step.display
    assert typed_text(step.provider) == step.display


def test_kept_run_persists_and_restores_review_rounds_and_defaults_old_rows(
    tmp_path: Path,
) -> None:
    session = Session(str(tmp_path))
    _wire_autonomy(session, make_charter())
    session.autonomy_review_rounds = 2
    kept = KeptRun.of(session, between=False)
    assert kept is not None and kept.counts.autonomy_review_rounds == 2

    raw = kept.model_dump(mode="json")
    restored = KeptRun.read(raw)
    assert restored is not None
    fresh = Session(str(tmp_path))
    _wire_autonomy(fresh, make_charter())
    restored.put_back(fresh)
    assert fresh.autonomy_review_rounds == 2

    # Existing run.json written before 5a lacks autonomy_review_rounds and still loads cleanly.
    del raw["counts"]["autonomy_review_rounds"]
    older = KeptRun.read(raw)
    assert older is not None and older.counts.autonomy_review_rounds == 0

    # A TurnTodoLoop restored from round 2 keeps round 2 and counts next round as 3.
    todo = TurnTodoLoop(fresh, message="Continue")
    todo.review_round = 2
    place = todo.place()
    resumed = TurnTodoLoop(fresh, message="Continue", place=place)
    assert resumed.review_round == 2
    assert resumed._rounds_used == 2


async def test_stuck_charter_turn_still_advances_autonomy(tmp_path: Path) -> None:
    """A charter turn that hits 'stuck' with open steps advances autonomy instead of hanging."""
    session = Session(str(tmp_path))
    charter = make_charter(max_iterations=20)
    _wire_autonomy(session, charter)

    polls = 0

    async def _poll() -> DodPoll:
        nonlocal polls
        polls += 1
        return DodPoll((DodItemResult("The suite is green", True, "GREEN", "worker"),))

    session.dod_poller = _poll
    registry, dispatcher = _dispatcher(session)
    mock = MockProvider(
        sequences={
            "test-brain": [
                _task_list(("Finish the work", "in_progress")),
                _say("Still working."),
                # Sent back to open item, replies in words again with no tool call -> stuck!
                _say("Nothing more right now."),
            ]
        }
    )
    await start_loop(session, TierRouter(lead_turns=99), mock, make_config(), registry, dispatcher)
    await session.add_user_message(first_prompt(charter))
    await wait_for_state(session, "complete")

    assert polls == 1
    assert session.autonomy_turns == 1
    assert session.autonomy_stop_reason == DOD_MET
    assert any(isinstance(e, AutonomySummary) for e in session.event_log.all_events)


async def test_fourth_turn_after_five_rounds_starts_no_sixth_round(tmp_path: Path) -> None:
    """Once all 5 review rounds are spent in earlier turns, a later turn still starts no round 6."""
    session = Session(str(tmp_path))
    charter = make_charter(max_iterations=30, definition_of_done=["d.txt exists"])
    _wire_autonomy(session, charter)
    session.autonomy_review_rounds = 5
    session.autonomy_turns = 3

    async def _poll() -> DodPoll:
        return DodPoll(
            (DodItemResult("d.txt exists", (tmp_path / "d.txt").exists(), "", "worker"),)
        )

    session.dod_poller = _poll
    registry, dispatcher = _dispatcher(session)
    mock = MockProvider(
        sequences={
            "test-brain": [
                _task_list(("Write d.txt", "in_progress"), ("Verify d.txt", "pending")),
                _call("fs_write", path="d.txt", content="d\n"),
                _call("fs_read", path="d.txt"),
                _task_list(("Write d.txt", "done"), ("Verify d.txt", "done")),
                _say("Yes, read d.txt.\n\nd.txt is written."),
                # No round 6 starts: compares once with the goal and ends cleanly.
                _say("Goal: met"),
            ]
        }
    )
    await start_loop(session, TierRouter(lead_turns=99), mock, make_config(), registry, dispatcher)
    await session.add_user_message(first_prompt(charter))
    await wait_for_state(session, "complete")

    loop_events = [e for e in session.event_log.all_events if isinstance(e, TodoLoop)]
    assert not any(e.kind == "review_started" for e in loop_events)
    assert not any(e.kind == "review_clean" for e in loop_events)
    assert any(e.kind == "compared" for e in loop_events)
    assert any(
        e.kind == "review_limit" and e.round == 5 and e.round_limit == 5 for e in loop_events
    )
    assert session.autonomy_review_rounds == 5
    assert session.autonomy_stop_reason == DOD_MET


async def test_charter_end_check_mode_checks_once_across_turns(tmp_path: Path) -> None:
    """Under loop.enforcement='end_check', the 1 check round also counts for the whole run."""
    session = Session(str(tmp_path))
    charter = make_charter(max_iterations=20, definition_of_done=["b.txt exists"])
    _wire_autonomy(session, charter)
    polls = 0

    async def _poll() -> DodPoll:
        nonlocal polls
        polls += 1
        return DodPoll((DodItemResult("b.txt exists", polls >= 2, "", "worker"),))

    session.dod_poller = _poll
    config = make_config()
    config.loop.enforcement = "end_check"
    registry, dispatcher = _dispatcher(session)
    mock = MockProvider(
        sequences={
            "test-brain": [
                _task_list(("Step 1", "in_progress"), ("Step 2", "pending")),
                _call("fs_write", path="a.txt", content="a\n"),
                _task_list(("Step 1", "done"), ("Step 2", "done")),
                _say("Done with a."),
                # Turn 1 end_check round 1:
                _call("fs_read", path="a.txt"),
                _say("Checked a."),
                # Turn 2: already used the 1 end_check round, so no second round starts.
                _call("fs_write", path="b.txt", content="b\n"),
                _say("Done with b."),
            ]
        }
    )
    await start_loop(session, TierRouter(lead_turns=99), mock, config, registry, dispatcher)
    await session.add_user_message(first_prompt(charter))
    await wait_for_state(session, "complete")

    started = [
        e.round
        for e in session.event_log.all_events
        if isinstance(e, TodoLoop) and e.kind == "review_started"
    ]
    assert started == [1]
    assert session.autonomy_review_rounds == 1
    assert session.autonomy_stop_reason == DOD_MET


async def test_gave_up_on_goal_charter_turn_still_advances_autonomy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even if a charter turn gives up on writing a goal, run_calls still advances autonomy."""
    from tstd.goal_steps import TurnGoalSteps

    session = Session(str(tmp_path))
    charter = make_charter(max_iterations=20)
    _wire_autonomy(session, charter)
    polls = 0

    async def _poll() -> DodPoll:
        nonlocal polls
        polls += 1
        return DodPoll((DodItemResult("The suite is green", True, "GREEN", "worker"),))

    session.dod_poller = _poll

    async def _give_up(self: TurnGoalSteps, *args: Any, **kwargs: Any) -> None:
        self.gave_up_on_goal = True

    monkeypatch.setattr(TurnGoalSteps, "after_batch", _give_up)
    registry, dispatcher = _dispatcher(session)
    mock = MockProvider(sequences={"test-brain": [_call("fs_write", path="a.txt", content="a\n")]})
    await start_loop(session, TierRouter(lead_turns=99), mock, make_config(), registry, dispatcher)
    await session.add_user_message(first_prompt(charter))
    await wait_for_state(session, "complete")

    assert polls == 1
    assert session.autonomy_turns == 1
    assert session.autonomy_stop_reason == DOD_MET
    assert any(isinstance(e, AutonomySummary) for e in session.event_log.all_events)


async def test_charter_goal_cannot_be_downgraded_or_wiped_on_later_turns(tmp_path: Path) -> None:
    """W5B-2: signed charter work_goal stays locked across Turn 2+."""
    from tstd.config import LoopConfig
    from tstd.protocol import UserTurn
    from tstd.tools.task_list import task_list as run_task_list
    from tstd.turn_rules import TurnRules

    session = Session(str(tmp_path))
    charter = make_charter(max_iterations=20)
    session.autonomy = True
    session.charter = charter

    rules1 = TurnRules(
        session,
        LoopConfig(enforcement="enforce", review="punch_list", review_rounds=5),
        "t1",
        message="Autonomous run.",
        asked="Autonomous run.",
        unattended=True,
    )
    await rules1.begin()
    assert session.work_goal is not None
    orig_req = session.work_goal.request
    await run_task_list(
        session=session, tasks=[{"content": "Write payment.py", "status": "in_progress"}]
    )
    rules1.todo.review_round = 1
    rules1.todo._sync_run_rounds()

    await session.event_log.add(
        UserTurn(
            session_id=session.id,
            turn_id="t2",
            content="Continue the autonomous run. Objective: Build the full payment engine.",
            seq=1,
        )
    )
    rules2 = TurnRules(
        session,
        LoopConfig(enforcement="enforce", review="punch_list", review_rounds=5),
        "t2",
        message="continue",
        asked="Continue the autonomous run.",
        unattended=True,
    )
    await rules2.begin()
    assert rules2.todo.goal_stays is True

    await run_task_list(
        session=session,
        tasks=[{"content": "Easy step", "status": "done"}],
        goal={"request": "Print hello only", "quality": "Prints hello", "check": "echo hi"},
    )
    assert session.work_goal is not None and session.work_goal.request == orig_req

    await run_task_list(session=session, tasks=[])
    assert session.work_goal is not None and session.work_goal.request == orig_req


async def test_stand_at_syncs_autonomy_review_rounds_on_resume(tmp_path: Path) -> None:
    """W5B-9: resuming a charter turn from turn.json syncs session.autonomy_review_rounds."""
    from tstd.todo_loop import TurnTodoLoop

    session = Session(str(tmp_path))
    session.autonomy = True
    session.autonomy_review_rounds = 0

    todo = TurnTodoLoop(
        session,
        mode="enforce",
        review="punch_list",
        review_rounds=5,
        place={"review_round": 2, "_rounds_before": 0},
    )
    assert todo.review_round == 2
    assert session.autonomy_review_rounds == 2
