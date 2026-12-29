"""A job that needs the person after a round that changed nothing is mailed (TD-5521).

Through the real loop, the real shell and the daemon's own alert, with the mail
itself caught.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, Chat, listed, met, named, say, shell, write
from tests.test_ending_table import BUILD, TEST, project
from tests.test_last_round import EMPTIED, STEP
from tests.test_pause_alert import Sent, _close, _config, _open, _settle, sent
from tests.test_scheduler_park import _NOW, _TOOL, _WAITING, _job, _provider
from tstd.config import LoopEnforcement
from tstd.daemon import Daemon
from tstd.mock import Script
from tstd.protocol import TurnComplete, TurnOutcome
from tstd.scheduler.models import Job
from tstd.scheduler.store import get_job, save_job
from tstd.session import Session
from tstd.todo_loop import TurnTodoLoop

__all__ = ["project", "sent"]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

DONE = listed((STEP, "done"), goal=GOAL)
BLOCKED = listed((STEP, "done"), ("Publish it", "blocked", "No login"), goal=GOAL)
FAILS = "check still fails: npm test (exited with code 1)"
STOPS = [say("a"), say("b"), say("c")]


async def _run(
    tmp_path: Path,
    project: Path,
    *script: Script,
    rounds: int = 3,
    mode: LoopEnforcement = "enforce",
    scheduled: bool = False,
) -> TurnComplete:
    """The job's first stop comes after *script*'s list; what follows is its review."""
    daemon, opened = await _open(tmp_path, "email")
    chat = Chat(project, review_rounds=rounds, mode=mode)
    chat.session.scheduled_run = scheduled
    daemon.session_registry._sessions[chat.session.id] = chat.session
    chat.session.event_log.subscribe(daemon._on_session_event)  # type: ignore[arg-type]
    begun = [listed((STEP, "in_progress"), goal=GOAL), write("one")]
    ended = await chat.send("Fix the total.", *begun, *script)
    await _settle()
    await chat.close()
    await _close(daemon, opened)
    return ended


def _failing(project: Path) -> None:
    (project / "test.code").write_text("1", encoding="utf-8")


@pytest.mark.parametrize("rounds", [1, 3])
@pytest.mark.parametrize(
    ("review", "line"),
    [
        pytest.param([shell(TEST)], FAILS, id="failed"),
        pytest.param([shell(TEST), EMPTIED], FAILS, id="failed-list-emptied"),
    ],
)
async def test_a_failed_check_in_a_round_that_changed_nothing_is_mailed(
    tmp_path: Path, project: Path, sent: Sent, rounds: int, review: list[Script], line: str
) -> None:
    _failing(project)
    ended = await _run(tmp_path, project, DONE, say("Ok."), *review, *STOPS, rounds=rounds)
    assert ended.outcome == "needs_you"
    assert sent == [("email", f"Needs you: {line}")]


async def test_a_check_never_run_again_in_the_last_round_is_mailed(
    tmp_path: Path, project: Path, sent: Sent
) -> None:
    _failing(project)
    review = [shell(BUILD), *STOPS]
    ended = await _run(tmp_path, project, shell(TEST), DONE, say("Ok."), *review, rounds=1)
    assert (ended.outcome, named(ended)) == ("needs_you", [("unsettled", TEST)])
    assert sent == [("email", "Needs you: has not passed: npm test (exited with code 1)")]


async def test_a_blocked_step_after_a_round_without_a_check_is_mailed(
    tmp_path: Path, project: Path, sent: Sent
) -> None:
    ended = await _run(tmp_path, project, BLOCKED, say("Ok."), *STOPS)
    assert ended.outcome == "needs_you"
    assert sent == [("email", "Needs you: blocked: Publish it (No login)")]


@pytest.mark.parametrize(
    ("script", "outcome"),
    [
        pytest.param([DONE, say("Ok."), *STOPS], "unchecked", id="nothing-needed"),
        pytest.param([DONE, say("Ok."), shell(TEST), *met("a", 3)], "checked", id="passed"),
        # The round's check passed: this ending is not the one that was asked for.
        pytest.param([BLOCKED, say("Ok."), shell(TEST), *STOPS], "needs_you", id="blocked-passed"),
    ],
)
async def test_other_endings_stay_unmailed(
    tmp_path: Path, project: Path, sent: Sent, script: list[Script], outcome: TurnOutcome
) -> None:
    ended = await _run(tmp_path, project, *script)
    assert (ended.outcome, sent) == (outcome, [])


@pytest.mark.parametrize("mode", ["enforce", "end_check"])
async def test_a_round_that_changed_a_file_is_not_this_ending(
    tmp_path: Path, project: Path, sent: Sent, mode: LoopEnforcement
) -> None:
    _failing(project)
    last = [EMPTIED] if mode == "enforce" else []
    review = [write("two"), shell(TEST), *last, *STOPS]
    ended = await _run(tmp_path, project, DONE, say("Ok."), *review, mode=mode)
    assert (ended.outcome, sent) == ("needs_you", [])


async def test_a_scheduled_job_mails_its_report_only(
    tmp_path: Path, project: Path, sent: Sent
) -> None:
    _failing(project)
    ended = await _run(tmp_path, project, DONE, say("Ok."), shell(TEST), *STOPS, scheduled=True)
    assert (ended.outcome, sent) == ("needs_you", [])


async def test_a_job_that_waits_for_leave_mails_the_alert_and_its_report(
    tmp_path: Path, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both stay (TD-5608): the alert says what it asks, the report which job it is."""
    reports: list[tuple[str, str]] = []

    async def report(_daemon: Daemon, job: Job, body: str, _when: datetime) -> None:
        reports.append((job.id, body))

    monkeypatch.setattr(Daemon, "_send_job_email", report)
    (tmp_path / "data").mkdir()
    (tmp_path / "ws").mkdir()
    job = _job(tmp_path / "ws", deliver_to="email", email_to="owner@example.com")
    save_job(tmp_path / "data", job)
    daemon = Daemon(data_dir=tmp_path / "data", provider=_provider("tool", "stream"))
    daemon.config = _config("email")
    daemon.config.presets["t"].brain.slug = "test-brain"
    try:
        await asyncio.wait_for(daemon.run_due_jobs(_NOW), timeout=20)
        await _settle()
        assert sent == [("email", f"Approval needed: {_TOOL}")]
        assert reports == [("inbox", _WAITING)]
        stored = get_job(tmp_path / "data", "inbox")
        assert stored is not None and stored.last_status == "waiting"
    finally:
        await daemon._shutdown()


async def test_the_next_turn_starts_without_the_last_ones_mark(project: Path) -> None:
    """A turn can end as "Needs you" before any round, when nobody wrote a goal."""
    session = Session(str(project))
    session.quiet_round_open = True
    TurnTodoLoop(session)
    assert not session.quiet_round_open
