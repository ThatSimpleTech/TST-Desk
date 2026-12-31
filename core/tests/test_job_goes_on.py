"""A scheduled run that a restart, an update or a crash cut goes on (TD-5587).

``test_goes_on.py`` has the tools: a crash is a copy of the data folder. The engine ticks
here as it does in the app, and the report goes into ``_scheduler_deliver``.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import ask, loopback_serve, window
from tests.test_between_steps import _RELEASE, _WAITS, _hold
from tests.test_goes_on import (
    _LONG,
    _chat,
    _crash,
    _daemon,
    _has,
    _of,
    _results,
)
from tests.test_server_wait import DOWN, _call, _say, _until, _waits
from tstd.daemon import Daemon
from tstd.protocol import (
    ApprovalRequest,
    AssistantDelta,
    RunJob,
    TurnComplete,
    TurnResumed,
    UserTurn,
)
from tstd.scheduler.history import JobRun, list_runs
from tstd.scheduler.models import CutRun, Job
from tstd.scheduler.park import UNANSWERED, await_turn_or_approval
from tstd.scheduler.runner import RecordingDeliver
from tstd.scheduler.slot import CUT_OFF
from tstd.scheduler.store import delete_job, get_job, jobs_path, list_jobs, save_job
from tstd.session import Session
from tstd.session_persist import SessionPersist
from tstd.turn_card import NO_TEST
from tstd.turn_seal import CUT_BY_RESTART, INTERRUPTED_BY_RESTART

SLOT = "2026-08-21T07:45:00+00:00"
FAR = "2099-01-01T09:00:00+00:00"


@pytest.fixture(autouse=True)
def _loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    return folder


@pytest.fixture
def data(tmp_path: Path) -> Path:
    folder = tmp_path / "d"
    folder.mkdir()
    return folder


def _save(data: Path, work: Path, **over: Any) -> Job:
    fields: dict[str, Any] = {
        "id": "inbox",
        "workspace": str(work),
        "instruction": "summarize the inbox",
        "cadence": "every 1 day",
        "next_run": SLOT,
        "deliver_to": "window",
    }
    job = Job.model_validate({**fields, **over})
    save_job(data, job)
    return job


def _job(data: Path, job_id: str = "inbox") -> Job:
    found = get_job(data, job_id)
    assert found is not None
    return found


def _running(data: Path, job_id: str = "inbox") -> CutRun:
    run = _job(data, job_id).running
    assert run is not None
    return run


async def _at_work(daemon: Daemon, data: Path, job_id: str = "inbox") -> Session:
    """The chat of the job's run, once the engine has begun it."""
    await _until(lambda: _job(data, job_id).running is not None, 30)
    return _chat(daemon, _running(data, job_id).session_id)


async def _settled(data: Path, job_id: str = "inbox") -> JobRun:
    """The one line of the job's runs, once it has its end."""

    def over() -> bool:
        runs = list_runs(data, job_id)
        return bool(runs) and runs[0].status != "waiting" and _job(data, job_id).running is None

    await _until(over, 30)
    (run,) = list_runs(data, job_id)
    return run


def _told(daemon: Daemon) -> list[tuple[str, str]]:
    assert isinstance(daemon._scheduler_deliver, RecordingDeliver)
    return list(daemon._scheduler_deliver.records)


def _begun(work: Path) -> list[str]:
    log = work / "log.txt"
    return log.read_text().splitlines() if log.exists() else []


#: What a run is told as that ran a command and tested nothing (TD-5607).
READ = f"{NO_TEST}\nThe inbox is read."


async def test_a_run_that_nothing_cut_is_told_in_the_same_words(data: Path, work: Path) -> None:
    _save(data, work)
    script = [_call("shell", command="echo begun >> log.txt"), _say("The inbox is read.")]
    async with _daemon(data, script) as (daemon, _):
        line = await _settled(data)
        assert (line.status, line.summary) == ("ok", READ)
        await _until(lambda: _told(daemon) == [("window", READ)])


# ── the run goes on ──────────────────────────────────────────────────────


@pytest.mark.parametrize("how", ["quit", "crash"])
async def test_a_run_cut_in_an_action_goes_on_and_is_told_once(
    tmp_path: Path, data: Path, work: Path, how: str
) -> None:
    _save(data, work)
    async with _daemon(data, [_call("shell", command=_LONG)]) as (daemon, _):
        first = await _at_work(daemon, data)
        await _has(work / "log.txt", "begun\n")
        run = _running(data)
        assert (run.trigger, run.slot, run.session_id) == ("schedule", SLOT, first.id)
        if how == "crash":
            data = _crash(data, tmp_path / "copy")
    async with _daemon(data, [_say("The inbox is read.")]) as (daemon, mock):
        line = await _settled(data)
        session = _chat(daemon, first.id)
        assert len(_of(session, TurnResumed)) == 1 and len(mock.calls) == 1
        assert _begun(work) == ["begun"]  # the action was not begun a second time
        assert _results(session)[0][0].startswith(CUT_BY_RESTART)
        assert (line.trigger, line.status, line.session_id) == ("schedule", "ok", first.id)
        assert (line.scheduled_for, line.started_at) == (SLOT, run.started_at)
        job = _job(data)
        assert (job.last_status, job.last_session_id) == ("ok", first.id)
        assert not job.run_open and job.running is None
        assert datetime.fromisoformat(str(job.next_run)) > datetime.now(UTC)
        await _until(lambda: _told(daemon) == [("window", READ)])
        assert not session.scheduled_run and session.reports_to is None
        chats = await daemon.session_registry.list_sessions()
        assert [chat.id for chat in chats] == [first.id]


async def test_the_turn_is_still_the_jobs_and_nobody_is_mailed_twice(
    tmp_path: Path, data: Path, work: Path
) -> None:
    _save(data, work, origin="agent", allow_skip_all=False, deliver_to="slack")
    slow = _say("one two three four")
    slow.chunk_delay = 0.4
    async with _daemon(data, [slow]) as (daemon, _):
        first = await _at_work(daemon, data)
        await _until(lambda: "two" in "".join(e.delta for e in _of(first, AssistantDelta)), 20)
        data = _crash(data, tmp_path / "copy")
    seen: list[tuple[bool, str | None, bool]] = []

    def look(_messages: Any) -> Any:
        chat = _chat(daemon, first.id)
        seen.append((chat.scheduled_run, chat.reports_to, chat.ignores_skip_all))
        return _say("Read.")

    async with _daemon(data, look) as (daemon, _):
        await _settled(data)
        assert seen == [(True, "slack", True)]


async def test_a_run_that_had_ended_gets_its_receipt(
    tmp_path: Path, data: Path, work: Path
) -> None:
    """The turn was over, and the job's row did not know yet."""
    _save(data, work)
    slow = _call("shell", command="echo begun >> log.txt; sleep 0.4")
    async with _daemon(data, [slow, _say("The inbox is read.")]) as (daemon, _):
        await _at_work(daemon, data)
        before = jobs_path(data).read_bytes()
        await _settled(data)
        copy = _crash(data, tmp_path / "copy")
    jobs_path(copy).write_bytes(before)
    for runs in (copy / "scheduler").glob("**/*.jsonl"):
        runs.unlink()
    async with _daemon(copy, []) as (daemon, mock):
        line = await _settled(copy)
        assert (line.status, line.summary) == ("ok", READ) and not mock.calls
        assert _told(daemon) == [("window", READ)]


async def test_a_message_that_was_never_sent_is_sent(
    tmp_path: Path, data: Path, work: Path
) -> None:
    """The stop came between the run's chat and its message."""
    _save(data, work, next_run=FAR)
    async with _daemon(data, []) as (daemon, _):
        raw = await daemon._start_session(str(work))
        assert raw is not None
        sid = str(json.loads(raw)["session_id"])
        chat = _chat(daemon, sid)
        await _until(lambda: (data / "sessions" / sid / "conversation.json").exists())
        assert not _of(chat, UserTurn)
    cut = CutRun(session_id=sid, started_at=SLOT, slot=SLOT)
    save_job(data, _job(data).model_copy(update={"next_run": SLOT, "running": cut}))
    async with _daemon(data, [_say("The inbox is read.")]) as (daemon, _):
        line = await _settled(data)
        assert (line.status, line.session_id) == ("ok", sid)
        assert [e.content for e in _of(_chat(daemon, sid), UserTurn)] == ["summarize the inbox"]


async def test_the_jobs_own_time_holds_over_the_restart(
    tmp_path: Path, data: Path, work: Path
) -> None:
    _save(data, work, max_run=600)
    async with _daemon(data, [_call("shell", command=_LONG)]) as (daemon, _):
        first = await _at_work(daemon, data)
        await _has(work / "log.txt", "begun\n")
        copy = _crash(data, tmp_path / "copy")
    disk = SessionPersist(copy)
    row = disk.load_turn(first.id)
    assert isinstance(row, dict) and row["kind"] == "scheduled"
    row["spent"]["lasted"] = 599.0
    disk.save_turn(first.id, row)
    slow = _say("one two three four five six seven eight nine ten")
    slow.chunk_delay = 0.5
    async with _daemon(copy, [slow]) as (daemon, _):
        line = await _settled(copy)
        assert line.status == "failed" and "10 minutes" in (line.summary or "")
        assert _chat(daemon, first.id).state == "cancelled"


async def test_an_update_waits_between_two_steps_of_the_run(data: Path, work: Path) -> None:
    _save(data, work)
    async with _daemon(data, [_call("shell", command=_WAITS)]) as (daemon, mock):
        first = await _at_work(daemon, data)
        await _has(work / "log.txt", "begun\n")
        async with window(daemon) as ws:
            asked = asyncio.create_task(ask(ws, _hold(), "drain_result"))
            await _until(lambda: daemon._drain.between_steps)
            (work / "go").touch()
            drained = await asked
        assert (drained["running"], drained["paused"]) == ([], [first.id])
        assert first.held_between_steps and len(mock.calls) == 1
    async with _daemon(data, [_say("The inbox is read.")]) as (daemon, _):
        line = await _settled(data)
        assert (line.status, line.session_id) == ("ok", first.id)
        assert line.summary.endswith("\nThe inbox is read.")
        assert _begun(work) == ["begun", "done"]


async def test_the_time_that_an_update_holds_it_is_not_the_jobs(tmp_path: Path) -> None:
    chat = Session(str(tmp_path))
    await chat.set_state("running")
    chat.held_between_steps = True
    waits = asyncio.create_task(await_turn_or_approval(chat, 0.3))
    await asyncio.sleep(1)
    assert not waits.done()
    chat.held_between_steps = False
    await _until(waits.done)
    with pytest.raises(TimeoutError, match="turn_complete"):
        await waits


async def test_a_new_time_that_was_set_during_the_run_stays(
    tmp_path: Path, data: Path, work: Path
) -> None:
    _save(data, work)
    async with _daemon(data, [_call("shell", command=_LONG)]) as (daemon, _):
        await _at_work(daemon, data)
        await _has(work / "log.txt", "begun\n")
        save_job(data, _job(data).model_copy(update={"next_run": FAR, "paused": True}))
        data = _crash(data, tmp_path / "copy")
    async with _daemon(data, [_say("The inbox is read.")]) as (daemon, _):
        line = await _settled(data)
        assert (line.status, line.scheduled_for) == ("ok", SLOT)
        assert (_job(data).next_run, _job(data).paused) == (FAR, True)


async def test_run_now_and_the_job_after_it_go_on(tmp_path: Path, data: Path, work: Path) -> None:
    """Neither moves a schedule, and what follows the cut run still follows it."""
    _save(data, work, next_run=FAR, then="next")
    _save(data, work, id="next", next_run=FAR, instruction="write the letter")
    async with _daemon(data, [_call("shell", command=_LONG)]) as (daemon, _):
        await daemon._handle_run_job(RunJob(job_id="inbox"))
        await _at_work(daemon, data)
        await _has(work / "log.txt", "begun\n")
        data = _crash(data, tmp_path / "copy")
    again = "echo begun >> next.txt; sleep 60"
    async with _daemon(data, [_say("The inbox is read."), _call("shell", command=again)]) as (
        daemon,
        _,
    ):
        assert (await _settled(data)).trigger == "manual"
        await _at_work(daemon, data, "next")
        await _has(work / "next.txt", "begun\n")
        assert (_running(data, "next").trigger, _running(data, "next").depth) == ("chained", 1)
        data = _crash(data, tmp_path / "copy2")
    async with _daemon(data, [_say("The letter is written.")]) as (daemon, _):
        line = await _settled(data, "next")
        assert (line.trigger, line.status, line.scheduled_for) == ("chained", "ok", None)
        assert line.note and "inbox" in line.note
        assert [job.next_run for job in list_jobs(data)] == [FAR, FAR]


@pytest.mark.server_wait
async def test_a_run_that_waited_for_its_model_server_goes_on(
    tmp_path: Path, data: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tstd.server_wait.FIRST_WAIT", 1.0)
    monkeypatch.setattr("tstd.server_wait.LONGEST_WAIT", 1.0)
    _save(data, work)
    async with _daemon(data, [DOWN] * 60) as (daemon, _):
        first = await _at_work(daemon, data)
        await _until(lambda: bool(_waits(first)), 30)
        data = _crash(data, tmp_path / "copy")
    async with _daemon(data, [_say("The inbox is read.")]) as (daemon, _):
        line = await _settled(data)
        assert (line.status, line.session_id) == ("ok", first.id)


# ── the run cannot go on: as before ──────────────────────────────────────


@pytest.mark.parametrize("how", ["quit", "crash"])
async def test_a_turn_that_cannot_go_on_ends_its_run_as_before(
    tmp_path: Path, data: Path, work: Path, how: str
) -> None:
    """After a crash what came of it is not known, and it is not repeated. A quit gave the
    slot back: the job runs anew."""
    _save(data, work)
    async with _daemon(data, [_call("shell", command=_LONG)]) as (daemon, _):
        first = await _at_work(daemon, data)
        await _has(work / "log.txt", "begun\n")
        if how == "crash":
            data = _crash(data, tmp_path / "copy")
    (data / "sessions" / first.id / "turn.json").write_text("{")
    async with _daemon(data, [_say("The inbox is read.")]) as (daemon, mock):
        line = await _settled(data)
        ends = [t.error_code for t in _of(_chat(daemon, first.id), TurnComplete)]
        assert ends == [INTERRUPTED_BY_RESTART]
        if how == "crash":
            assert (line.status, line.summary) == ("failed", CUT_OFF) and not mock.calls
        else:
            assert (line.status, line.scheduled_for) == ("ok", SLOT)
            assert line.session_id != first.id


async def test_the_turn_of_a_job_that_is_gone_goes_on_nowhere(
    tmp_path: Path, data: Path, work: Path
) -> None:
    _save(data, work)
    async with _daemon(data, [_call("shell", command=_LONG)]) as (daemon, _):
        first = await _at_work(daemon, data)
        await _has(work / "log.txt", "begun\n")
        copy = _crash(data, tmp_path / "copy")
    delete_job(copy, "inbox")
    async with _daemon(copy, []) as (daemon, mock):
        rows = json.loads(await daemon._handle_list_sessions())["sessions"]
        assert [row["attention"] for row in rows] == ["cut_off"]
        await daemon._ensure_restored(first.id)
        ends = [t.error_code for t in _of(_chat(daemon, first.id), TurnComplete)]
        assert ends == [INTERRUPTED_BY_RESTART] and not mock.calls


def test_a_mark_that_cannot_be_read_costs_no_job(data: Path, work: Path) -> None:
    _save(data, work)
    file = jobs_path(data)
    text = file.read_text().replace('"running": null', '"running": {"session_id": 3}')
    assert text != file.read_text()
    file.write_text(text)
    assert _job(data).running is None


# ── the run waits for the person ─────────────────────────────────────────


async def test_a_run_that_waits_for_a_yes_waits_on_with_its_card(
    tmp_path: Path, data: Path, work: Path
) -> None:
    _save(data, work)
    ask = _call("shell", command="echo begun >> log.txt")
    async with _daemon(data, [ask], ask=True) as (daemon, _):
        await _until(lambda: _job(data).last_status == "waiting", 30)
        parked = _job(data).parked_session_id
        assert parked is not None and _job(data).running is None
        await _until(lambda: len(_told(daemon)) == 1)
        data = _crash(data, tmp_path / "copy")
    async with _daemon(data, [_say("The inbox is read.")], ask=True) as (daemon, _):
        session = _chat(daemon, parked)
        await _until(lambda: session.state == "awaiting_approval", 20)
        assert _job(data).last_status == "waiting" and _told(daemon) == []
        assert session.resolve_approval(_of(session, ApprovalRequest)[-1].tool_call_id, True)
        line = await _settled(data)
        assert (line.status, line.summary) == ("ok", READ)
        assert _begun(work) == ["begun"]
        await _until(lambda: _job(data).parked_session_id is None)  # after the history


async def test_the_start_is_not_over_before_the_chat_of_a_run_is_back(
    tmp_path: Path, data: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scheduler opens it, and the look through the chats comes by meanwhile. An engine
    without its app would find nothing at work then, and end (TD-5603)."""
    _save(data, work)
    async with _daemon(data, [_call("shell", command=_LONG)]) as (daemon, _):
        first = await _at_work(daemon, data)
        await _has(work / "log.txt", "begun\n")
        data = _crash(data, tmp_path / "copy")
    revive, survey = Daemon._revive_session, Daemon._survey_waiting

    async def slowly(self: Daemon, *given: Any, **named: Any) -> None:
        await asyncio.sleep(0.5)
        await revive(self, *given, **named)

    async def behind_the_scheduler(self: Daemon) -> int:
        await _until(lambda: not self._restore_pending)
        return await survey(self)

    monkeypatch.setattr(Daemon, "_revive_session", slowly)
    monkeypatch.setattr(Daemon, "_survey_waiting", behind_the_scheduler)
    async with _daemon(data, [_say("The inbox is read.")]) as (daemon, _):
        assert _chat(daemon, first.id).at_work and await daemon._is_needed()
        assert (await _settled(data)).status == "ok"


async def test_a_card_whose_turn_cannot_come_back_was_never_answered(
    tmp_path: Path, data: Path, work: Path
) -> None:
    _save(data, work)
    ask = _call("shell", command="echo begun >> log.txt")
    async with _daemon(data, [ask], ask=True):
        await _until(lambda: _job(data).last_status == "waiting", 30)
        parked = _job(data).parked_session_id
        data = _crash(data, tmp_path / "copy")
    (data / "sessions" / str(parked) / "turn.json").write_text("{")
    async with _daemon(data, [], ask=True):
        line = await _settled(data)
        assert (line.status, line.summary) == ("failed", UNANSWERED)


async def test_after_a_second_crash_at_one_step_the_job_waits_for_its_person(
    tmp_path: Path, data: Path, work: Path
) -> None:
    """The run is parked with the reason, as one with an open card, and the tick goes on."""
    _save(data, work)
    sid = ""
    for number in (1, 2):
        async with _daemon(data, lambda _: _call("shell", command=_LONG)) as (daemon, _):
            sid = (await _at_work(daemon, data)).id
            await _has(work / "log.txt", "begun\n" * number)
            data = _crash(data, tmp_path / f"copy{number}")
    async with _daemon(data, lambda _: _say("I leave it.")) as (daemon, mock):
        await _until(lambda: _job(data).last_status == "waiting", 30)
        session = _chat(daemon, sid)
        assert session.state == "paused" and not mock.calls
        job = _job(data)
        assert job.parked_session_id == sid and job.running is None
        assert (job.last_summary or "").startswith("TST Desk crashed twice at the same step")
        await _until(lambda: len(_told(daemon)) == 1)
        assert _told(daemon)[0][1].startswith("7:45 AM job is waiting for you: TST Desk crashed")
        await session.resume()
        line = await _settled(data)
        assert (line.status, line.summary) == ("ok", f"{NO_TEST}\nI leave it.")
        assert _begun(work) == ["begun", "begun"]


async def test_the_second_run_of_a_day_stands_behind_the_one_that_was_cut(
    tmp_path: Path, data: Path, work: Path
) -> None:
    """The slot is taken already: the tick after the restart begins no second run."""
    soon = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    _save(data, work, cadence=None, next_run=soon)
    async with _daemon(data, [_call("shell", command=_LONG)]) as (daemon, _):
        first = await _at_work(daemon, data)
        await _has(work / "log.txt", "begun\n")
    assert not _job(data).run_open and _job(data).next_run is not None  # a quit: due again
    async with _daemon(data, [_say("The inbox is read.")]) as (daemon, mock):
        line = await _settled(data)
        assert line.session_id == first.id and len(mock.calls) == 1
        assert _job(data).paused and _job(data).next_run is None


async def test_update_hold_time_is_excluded_from_lasted_after_restart(
    tmp_path: Path, data: Path, work: Path
) -> None:
    """W3B-4: sit_out(held=True) shifts turn_start too so spent['lasted'] excludes update-hold
    wait time and max_run does not kill a restarted scheduled job prematurely."""
    import time

    _save(data, work, max_run=60)
    script = [_call("shell", command=_WAITS), _call("shell", command=_LONG)]
    async with _daemon(data, script) as (daemon, _):
        t0 = time.monotonic()
        first = await _at_work(daemon, data)
        await _has(work / "log.txt", "begun\n")
        async with window(daemon) as ws:
            asked = asyncio.create_task(ask(ws, _hold(), "drain_result"))
            await _until(lambda: daemon._drain.between_steps)
            (work / "go").touch()
            await asked
            assert first.held_between_steps
            await asyncio.sleep(2.5)
            await ask(ws, _RELEASE, "drain_result")
        await _has(work / "log.txt", "begun\ndone\nbegun\n")
        elapsed = time.monotonic() - t0
        copy = _crash(data, tmp_path / "copy")
    disk = SessionPersist(copy)
    row = disk.load_turn(first.id)
    assert isinstance(row, dict)
    spent = row["spent"]
    lasted, worked = float(spent["lasted"]), float(spent["worked"])
    assert abs(lasted - worked) < 0.25, f"update hold leaked into lasted: {spent}"
    assert lasted < elapsed - 2.0, f"lasted={lasted} did not exclude 2.5s hold (elapsed={elapsed})"
    async with _daemon(copy, [_say("The inbox is read.")]) as (daemon, _):
        line = await _settled(copy)
        assert line.status == "ok" and line.session_id == first.id
