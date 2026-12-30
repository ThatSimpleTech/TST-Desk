"""A scheduled job's receipt says how the job ended (TD-5521).

Nobody watches a scheduled run. "Ran" was the word for one that did its work,
for one nothing checked and for one that stopped with half of it blocked.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.test_dispatch import make_config
from tests.test_turn_outcome import _call, _exits, _python
from tstd.config import DEFAULT_REVIEW_ROUNDS, LoopConfig, LoopEnforcement
from tstd.daemon import Daemon, _job_entry
from tstd.mock import MockProvider, Script
from tstd.protocol import ApprovalRequest, TurnComplete, TurnNeed
from tstd.scheduler.edit import apply_job_edit
from tstd.scheduler.email_delivery import deliver_job
from tstd.scheduler.history import history_path, list_runs
from tstd.scheduler.models import DeliverTo, Job
from tstd.scheduler.runner import (
    NO_REPORT,
    NOT_TRUSTED_NOTE,
    InFlight,
    RecordingDeliver,
    begin_manual_run,
    job_ending,
)
from tstd.scheduler.store import get_job, save_job
from tstd.session import Session
from tstd.turn_card import make_card

NOW = datetime(2026, 8, 21, 18, 0, tzinfo=UTC)
GOAL = {"request": "Send the report", "quality": "Right numbers", "check": "Read it again"}
#: What stands below the card's title. The title stands beside the receipt in the window.
LEFT = "One part could not be done here."
FAILED = "A test still fails, so it may not work."
UNTESTED = "No test shows yet that it is right."
LOOK_OVER = "Something may be missing, so please look it over."


def _list(status: str, note: str | None = None) -> Script:
    task = {"content": "Send it", "status": status, **({"note": note} if note else {})}
    return Script(
        kind="tool_call",
        tool_name="task_list",
        tool_arguments=json.dumps({"goal": GOAL, "tasks": [task]}),
    )


def _say(text: str) -> Script:
    return Script(kind="text", content=text)


BLOCKED = [_list("blocked", "No mail login"), *[_say("I could not send it.")] * 3]
UNCHECKED = [_list("completed"), *[_say("I sent it.")] * 3]
ASKS = Script(kind="tool_call", tool_name="shell", tool_arguments='{"command": "echo hi"}')


def _fails(file: str) -> Script:
    """Runs *file* of the job's folder, which ends with 3."""
    return _call("shell", command=f"{_python('').split(' -c ', 1)[0]} {file}")


async def _run(
    tmp_path: Path,
    script: list[Script],
    deliver_to: DeliverTo = "window",
    rules: str = "",
    checks: list[Script] | None = None,
    worker: list[Script] | None = None,
    instruction: str = "Send the report",
    review_rounds: int = DEFAULT_REVIEW_ROUNDS,
) -> tuple[Daemon, Path]:
    data, work = tmp_path / "data", tmp_path / "ws"
    data.mkdir()
    work.mkdir()
    for file in ("check_report.py", "send.py"):
        (work / file).write_text("raise SystemExit(3)", encoding="utf-8")
    if rules:
        (work / "AGENTS.md").write_text(rules, encoding="utf-8")
    job = Job(
        id="report",
        workspace=str(work),
        instruction=instruction,
        cadence="every 1 hour",
        next_run="2026-08-21T17:45:00+00:00",
        deliver_to=deliver_to,
        email_to="owner@example.com" if deliver_to == "email" else None,
        allow_skip_all=checks is not None,
    )
    save_job(data, job)
    # The first two answers are the brain's; the worker model takes over after.
    said = {"test-brain": script, "test-worker": checks or worker or []}
    daemon = Daemon(data_dir=data, provider=MockProvider(sequences=said))
    loop = LoopConfig(review_rounds=review_rounds)
    daemon.config = make_config().model_copy(update={"loop": loop})
    daemon.skip_all_approvals = checks is not None
    try:
        await asyncio.wait_for(daemon.run_due_jobs(NOW), timeout=20)
    except BaseException:
        await daemon._shutdown()
        raise
    return daemon, data


def _stored(data: Path) -> Job:
    job = get_job(data, "report")
    assert job is not None
    return job


async def test_a_job_with_something_blocked_needs_you_and_says_what(tmp_path: Path) -> None:
    daemon, data = await _run(tmp_path, BLOCKED)
    try:
        job, (run,) = _stored(data), list_runs(data, "report")
        assert (job.last_status, job.last_outcome) == ("ok", "needs_you")
        assert (run.status, run.outcome) == ("ok", "needs_you")
        assert (job.last_card, run.card) == ("not_finished", "not_finished")
        assert (job.last_summary or "").startswith(LEFT)
        ((channel, told),) = daemon._scheduler_deliver.records
        assert channel == "window" and told.startswith(LEFT)
        # The chat it ran in keeps saying so in the list, too.
        rows = json.loads(await daemon._handle_list_sessions())["sessions"]
        assert [(row["attention"], row["card"]) for row in rows] == [("needs_you", "not_finished")]
    finally:
        await daemon._shutdown()


@pytest.mark.folder_trust
async def test_what_it_needs_comes_before_the_note_about_the_folder(tmp_path: Path) -> None:
    daemon, data = await _run(tmp_path, BLOCKED, rules="Be brief.\n")
    try:
        lines = (_stored(data).last_summary or "").splitlines()
        assert lines[0].startswith(LEFT)
        assert lines[1] == NOT_TRUSTED_NOTE
    finally:
        await daemon._shutdown()


@pytest.mark.parametrize(
    ("channel", "opens"),
    [
        ("window", f"{LOOK_OVER}\nI sent it."),
        ("slack", f"Done, not checked\n{LOOK_OVER}\nI sent it."),
    ],
)
async def test_the_ending_is_said_once_on_every_channel(
    tmp_path: Path, channel: DeliverTo, opens: str
) -> None:
    """The window shows it beside the receipt; a message has only its text."""
    daemon, data = await _run(tmp_path, UNCHECKED, channel, worker=[_say("I sent it.")] * 6)
    try:
        job = _stored(data)
        assert (job.last_status, job.last_outcome) == ("ok", "unchecked")
        assert (job.last_summary or "").startswith(f"{LOOK_OVER}\nI sent it.")
        ((_, told),) = daemon._scheduler_deliver.records
        assert told.startswith(opens)
    finally:
        await daemon._shutdown()


@pytest.mark.parametrize("channel", ["window", "slack"])
async def test_a_check_that_never_passed_again_is_in_the_receipt(
    tmp_path: Path, channel: DeliverTo
) -> None:
    script = [_list("completed"), _say("It is right.")]
    checks = [_say("It is."), *[_fails("send.py"), _exits(0), _say("I sent it.")] * 3]
    daemon, data = await _run(tmp_path, script, channel, checks=checks)
    try:
        job = _stored(data)
        assert (job.last_status, job.last_outcome) == ("ok", "unchecked")
        assert (job.last_summary or "").startswith(f"{FAILED}\nIt is right.")
        ((_, told),) = daemon._scheduler_deliver.records
        title = "" if channel == "window" else "Not finished\n"
        assert told.startswith(f"{title}{FAILED}\nIt is right.")
        assert told.count("Not finished") == (channel != "window") and "exited" not in told
    finally:
        await daemon._shutdown()


@pytest.mark.goal_gate
async def test_a_step_left_as_done_is_in_the_receipt(tmp_path: Path) -> None:
    """Nobody read the note about it in the chat. Which step it is stands in the panel."""
    done, no = _list("completed"), _say("no, the total is missing")
    rest = [done, no, done, no, *[_say("I sent it.")] * 6]
    daemon, data = await _run(tmp_path, [_list("in_progress"), _edit(1)], worker=rest)
    try:
        job = _stored(data)
        assert (job.last_status, job.last_outcome) == ("ok", "unchecked")
        left = 'Some of it is left. Write "continue" to go on.'
        assert (job.last_card, job.last_summary) == ("not_finished", f"{left}\nI sent it.")
    finally:
        await daemon._shutdown()


NEEDS_A_LOGIN = "Needs you\nA mail login."
NOT_CHECKED = f"Done, not checked\n{UNTESTED}"
LOOK = f"Done, not checked\n{LOOK_OVER}"
REPORT = "Sales are up 4 percent.\n\nThe table is in report.md."
COMPARED = "I compared it with the request and nothing is missing."


@pytest.mark.parametrize("channel", ["window", "slack", "email"])
@pytest.mark.parametrize(
    ("last", "outcome", "report"),
    [
        (f"{REPORT}\n\nGoal: met", NOT_CHECKED, REPORT),
        ("**Goal: met.**", NOT_CHECKED, REPORT),
        ("Goal: needs the user, a mail login", NEEDS_A_LOGIN, REPORT),
        (REPORT, LOOK, REPORT),
        (f"{COMPARED}\n\nGoal: met", NOT_CHECKED, f"{REPORT}\n\n{COMPARED}"),
    ],
    ids=["with the line", "only the line", "needs the user", "never the line", "other words"],
)
async def test_what_a_job_sends_is_its_report_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    either_gate: str,
    channel: DeliverTo,
    last: str,
    outcome: str,
    report: str,
) -> None:
    """It is asked for its final reply more than once, with a line for the app. How the goal
    stands is none of the report in other words either, once the app has asked (TD-5612). With
    the gate on, the first question is about the step, and the words may be its report."""
    if last.startswith(COMPARED) and either_gate == "gate off":
        report = REPORT
    mails: list[str] = []

    async def send(self: Daemon, job: Job, body: str, when: datetime) -> None:
        mails.append(body)

    monkeypatch.setattr(Daemon, "_send_job_email", send)
    script = [_list("completed"), _say(REPORT)]
    daemon, data = await _run(tmp_path, script, channel, worker=[_say(last)] * 6)
    try:
        sent = mails or [told for _, told in daemon._scheduler_deliver.records]
        assert len(sent) == 1
        opened = outcome.split("\n", 1)[1] if channel == "window" else outcome
        assert sent[0].startswith(opened)
        assert sent[0].removeprefix(opened).strip() == report
        assert report in (_stored(data).last_summary or "")
    finally:
        await daemon._shutdown()


@pytest.mark.parametrize("channel", ["window", "slack"])
async def test_what_a_job_changed_after_its_report_is_told_below_it(
    tmp_path: Path, channel: DeliverTo
) -> None:
    script = [_list("completed"), _say(REPORT)]
    last = [_say("The table had a wrong number; it is right now.\n\nGoal: met")] * 4
    daemon, data = await _run(tmp_path, script, channel, checks=[_edit(1), *last])
    try:
        ((_, told),) = daemon._scheduler_deliver.records
        said = f"{REPORT}\n\nThe table had a wrong number; it is right now."
        assert told.endswith(said) and told.count("Sales are up") == 1
        assert (_stored(data).last_summary or "").endswith(said)
    finally:
        await daemon._shutdown()


@pytest.mark.parametrize("left", ["check", "item"])
async def test_a_job_whose_review_rounds_are_used_up_needs_you(tmp_path: Path, left: str) -> None:
    """Nobody will look again, so the person is told, with everything still open."""
    script = [_list("completed"), _say("It is right.")]
    after = [_list("in_progress")] if left == "item" else []
    checks = [_fails("check_report.py"), _exits(0), *after, *[_say("I sent it.")] * 3]
    daemon, data = await _run(tmp_path, script, checks=checks, review_rounds=1)
    try:
        job, (run,) = _stored(data), list_runs(data, "report")
        assert (job.last_status, job.last_outcome) == ("ok", "needs_you")
        assert (run.status, run.outcome) == ("ok", "needs_you")
        assert (job.last_summary or "").startswith(f"{FAILED}\n")
        ((_, told),) = daemon._scheduler_deliver.records
        assert told.startswith(f"{FAILED}\n") and "Send it" not in told
        rows = json.loads(await daemon._handle_list_sessions())["sessions"]
        assert [row["attention"] for row in rows] == ["needs_you"]
    finally:
        await daemon._shutdown()


async def test_a_job_that_only_said_the_goal_is_met_did_not_fail(tmp_path: Path) -> None:
    met = [_say("Goal: met")] * 6
    daemon, data = await _run(tmp_path, [_list("completed"), *met], worker=met)
    try:
        job = _stored(data)
        assert (job.last_status, job.last_summary) == ("ok", NO_REPORT)
    finally:
        await daemon._shutdown()


async def test_a_command_that_is_no_plain_check_leaves_the_job_unchecked(tmp_path: Path) -> None:
    """It failed once and others passed since, so nobody has to do anything."""
    script = [_list("completed"), _say("It is right.")]
    checks = [_fails("send.py"), _exits(0), *[_say("I sent it.")] * 3]
    daemon, data = await _run(tmp_path, script, checks=checks, review_rounds=1)
    try:
        job = _stored(data)
        assert (job.last_status, job.last_outcome) == ("ok", "unchecked")
        assert (job.last_card, (job.last_summary or "").split("\n", 1)[0]) == (
            "not_finished",
            FAILED,
        )
    finally:
        await daemon._shutdown()


def _edit(n: int) -> Script:
    page = {"path": "report.html", "content": f"v{n}"}
    return Script(kind="tool_call", tool_name="fs_write", tool_arguments=json.dumps(page))


@pytest.mark.goal_gate
async def test_the_goal_the_app_writes_is_the_jobs_own_text(tmp_path: Path) -> None:
    """TD-5524: a scheduled job whose model never writes a goal does its work."""
    checks = [*[_edit(n) for n in range(2, 6)], *[_say("I sent it.")] * 6]
    daemon, data = await _run(tmp_path, [_edit(0), _edit(1)], checks=checks)
    try:
        job = _stored(data)
        session = daemon.session_registry.get(job.last_session_id or "")
        assert session is not None and session.work_goal is not None
        assert session.work_goal.request == "Send the report"
        assert (tmp_path / "ws" / "report.html").read_text() == "v5"
        assert (job.last_status, job.last_outcome) == ("ok", "unchecked")
    finally:
        await daemon._shutdown()


@pytest.mark.goal_gate
async def test_a_job_that_says_nothing_to_do_needs_you(tmp_path: Path) -> None:
    checks = [_edit(n) for n in range(2, 60)]
    daemon, data = await _run(tmp_path, [_edit(0), _edit(1)], checks=checks, instruction="continue")
    try:
        assert _stored(data).last_outcome == "needs_you"
        ((_, told),) = daemon._scheduler_deliver.records
        assert _stored(data).last_card == "needs_you"
        assert told.startswith("What should be ready at the end?")
        assert not (tmp_path / "ws" / "report.html").exists()
    finally:
        await daemon._shutdown()


async def test_a_run_that_waited_for_an_approval_says_it_as_well(tmp_path: Path) -> None:
    daemon, data = await _run(tmp_path, [ASKS, *BLOCKED])
    try:
        job = _stored(data)
        assert (job.last_status, job.last_outcome) == ("waiting", None)
        session = daemon.session_registry.get(job.last_session_id or "")
        assert isinstance(session, Session)
        card = next(e for e in session.event_log.all_events if isinstance(e, ApprovalRequest))
        assert session.resolve_approval(card.tool_call_id, True)
        (watcher,) = [t for t in daemon._tasks if t.get_name() == "park:report"]
        await asyncio.wait_for(watcher, timeout=10)
        job, (run,) = _stored(data), list_runs(data, "report")
        assert (job.last_status, job.last_outcome) == ("ok", "needs_you")
        assert (run.status, run.outcome) == ("ok", "needs_you")
        assert (job.last_card, run.card) == ("not_finished", "not_finished")
        assert (job.last_summary or "").startswith(LEFT)
    finally:
        await daemon._shutdown()


async def test_a_turn_that_was_no_job_and_a_failed_one_have_no_outcome(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    daemon, data = await _run(tmp_path / "a", [_say("Nothing new today.")])
    await daemon._shutdown()
    job = _stored(data)
    assert (job.last_status, job.last_outcome) == ("ok", None)
    assert job.last_summary == "Nothing new today."
    daemon, data = await _run(tmp_path / "b", [Script(kind="error", error_code="auth_error")])
    await daemon._shutdown()
    job = _stored(data)
    assert (job.last_status, job.last_outcome) == ("failed", None)


async def test_an_edit_keeps_it_and_a_newer_builds_word_costs_no_row(tmp_path: Path) -> None:
    daemon, data = await _run(tmp_path, BLOCKED)
    await daemon._shutdown()
    job = _stored(data)
    edited = apply_job_edit(
        job,
        workspace=None,
        instruction="Send it twice",
        cadence=None,
        next_run=None,
        deliver_to=None,
        paused=False,
        timezone=None,
        known_workspaces=[job.workspace],
        preset=None,
        engine=None,
        known_presets={},
        grace=None,
        retries=None,
        retry_delay=None,
    )
    assert (edited.instruction, edited.last_outcome) == ("Send it twice", "needs_you")
    path = history_path(data, "report")
    path.write_text(path.read_text().replace('"needs_you"', '"half_done"'))
    (run,) = list_runs(data, "report")
    assert (run.status, run.outcome) == ("ok", None)
    assert _job_entry(job, InFlight()).last_outcome == "needs_you"


OPEN = [_list("in_progress"), *[_say("I will send it next.")] * 2]
_NEXT = [_say("The next one ran.")] * 4


@pytest.mark.parametrize("mode", ["remind", "off", "end_check"])
async def test_an_open_item_holds_nothing_back_where_the_loop_does_not_run(
    tmp_path: Path, mode: LoopEnforcement
) -> None:
    """There the model may forget to tick an item, and the next job ran all the same."""
    data, work = tmp_path / "data", tmp_path / "ws"
    data.mkdir()
    work.mkdir()
    for name, then, day in [("report", "after", 21), ("after", None, 22)]:
        save_job(
            data,
            Job(
                id=name,
                workspace=str(work),
                instruction=name,
                cadence="every 1 hour",
                next_run=f"2026-08-{day}T17:45:00+00:00",
                deliver_to="window",
                then=then,
            ),
        )
    replies = {"test-brain": [_list("in_progress"), *[_say("The report is built.")] * 8]}
    daemon = Daemon(data_dir=data, provider=MockProvider(sequences=replies))
    daemon.config = make_config().model_copy(update={"loop": LoopConfig(enforcement=mode)})
    try:
        await asyncio.wait_for(daemon.run_due_jobs(NOW), timeout=20)
        assert [run.status for run in list_runs(data, "report")] == ["ok"]
        assert [run.status for run in list_runs(data, "after")] == ["ok"]
    finally:
        await daemon._shutdown()


@pytest.mark.parametrize("start", ["clock", "run now", "follow-on"])
@pytest.mark.parametrize(
    ("script", "goes_on"), [(OPEN, False), (BLOCKED, True)], ids=["open", "blocked"]
)
async def test_work_left_open_starts_no_follow_on(
    tmp_path: Path, start: str, script: list[Script], goes_on: bool
) -> None:
    """The next job would use what was never made. A blocked item stops none, as before."""
    data, work = tmp_path / "data", tmp_path / "ws"
    data.mkdir()
    work.mkdir()
    chain = ["first", "report", "after"] if start == "follow-on" else ["report", "after"]
    for name, then in zip(chain, [*chain[1:], None], strict=True):
        due = "2026-08-21T17:45:00+00:00" if name == chain[0] else "2026-08-22T17:45:00+00:00"
        save_job(
            data,
            Job(
                id=name,
                workspace=str(work),
                instruction=name,
                cadence="every 1 hour",
                next_run=due,
                deliver_to="window",
                then=then,
            ),
        )
    before = [_say("The first one ran.")] if start == "follow-on" else []
    replies = {"test-brain": [*before, *script, *_NEXT]}
    daemon = Daemon(data_dir=data, provider=MockProvider(sequences=replies))
    daemon.config = make_config()
    try:
        if start == "run now":
            job = await begin_manual_run(data, "report", daemon._in_flight)
            assert isinstance(job, Job)
            await asyncio.wait_for(daemon._finish_manual_run(job), timeout=20)
        else:
            await asyncio.wait_for(daemon.run_due_jobs(NOW), timeout=20)
        (run,) = list_runs(data, "report")
        assert (run.status, run.outcome) == ("ok", "needs_you")
        assert len(list_runs(data, "after")) == (1 if goes_on else 0)
    finally:
        await daemon._shutdown()


@pytest.mark.parametrize("channel", ["window", "slack", "email"])
async def test_what_an_earlier_job_left_opens_the_receipt_once(
    tmp_path: Path, channel: DeliverTo
) -> None:
    """The job itself is done; a check from before it still has to pass."""
    session = Session(str(tmp_path))
    old = TurnNeed(kind="unsettled", text="npm test", reason="exited with code 1")
    end = TurnComplete(session_id=session.id, seq=1, tokens=1, cost=0.0, tier="brain", duration=1.0)
    shown = make_card("checked", [], [old])
    left = {"outcome": "checked", "before": [old], "card": shown}
    await session.event_log.add(end.model_copy(update=left))
    outcome, card, head, left_over = job_ending(session)
    assert (outcome, card, left_over) == ("checked", "done", True)
    assert head == "An older test still fails."
    deliver = RecordingDeliver()
    await deliver_job(deliver, tmp_path, None, channel, f"{head}\nI sent it.", NOW, card=card)
    title = "" if channel == "window" else "Done\n"
    assert deliver.records == [(channel, f"{title}{head}\nI sent it.")]
