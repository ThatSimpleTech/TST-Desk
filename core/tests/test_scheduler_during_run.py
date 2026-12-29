"""A job changed while it runs, stopped from its card, brought back (TD-5533)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.test_loop import make_config
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.protocol import SaveJob
from tstd.scheduler.edit import apply_job_edit
from tstd.scheduler.history import append_run, history_path, list_runs
from tstd.scheduler.models import DeliverTo, Job
from tstd.scheduler.park import follow_parked
from tstd.scheduler.runner import InFlight, RecordingDeliver, TurnResult, run_due_jobs
from tstd.scheduler.store import (
    delete_job,
    get_job,
    jobs_path,
    list_jobs,
    restorable_jobs,
    restore_job,
    save_job,
)
from tstd.session import Session

_SLOT = "2026-08-21T14:30:00+00:00"
_NOW = datetime(2026, 8, 21, 15, 0, tzinfo=UTC)
_NEXT_SLOT = "2026-08-21T16:00:00+00:00"
_MOVED = "2026-09-01T09:00:00+00:00"


def _job(workspace: Path, **over: Any) -> Job:
    fields: dict[str, Any] = {
        "id": "inbox",
        "workspace": str(workspace),
        "instruction": "summarize the inbox",
        "cadence": "every 1 hour",
        "next_run": _SLOT,
        "deliver_to": "window",
    }
    return Job(**{**fields, **over})


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    return folder


async def _tick(
    data: Path, during: Callable[[], Any], result: TurnResult | None = None
) -> RecordingDeliver:
    """One scheduler tick; *during* is what the person does while the job runs."""
    deliver = RecordingDeliver()

    async def turn(_workspace: Path, _message: str) -> TurnResult:
        during()
        return result or TurnResult("digest ready", session_id="sess-1")

    await run_due_jobs(data, _NOW, run_turn=turn, deliver=deliver)
    return deliver


def _edit(data: Path, **changes: Any) -> None:
    current = get_job(data, "inbox")
    assert current is not None
    save_job(data, current.model_copy(update=changes))


# ── What the person changed during the run stays changed ──────────────


async def test_a_pause_during_a_scheduled_run_stays(tmp_path: Path, workspace: Path) -> None:
    save_job(tmp_path, _job(workspace))
    await _tick(tmp_path, lambda: _edit(tmp_path, paused=True))
    [stored] = list_jobs(tmp_path)
    assert stored.paused is True
    # The slot that ran is still spent, so Resume does not fire it again.
    assert stored.next_run == _NEXT_SLOT
    assert stored.last_status == "ok"
    assert stored.last_summary == "digest ready"


async def test_an_edit_during_a_scheduled_run_stays(tmp_path: Path, workspace: Path) -> None:
    save_job(tmp_path, _job(workspace))
    deliver = await _tick(
        tmp_path,
        lambda: _edit(tmp_path, instruction="only the unread ones", deliver_to="slack"),
    )
    [stored] = list_jobs(tmp_path)
    assert stored.instruction == "only the unread ones"
    assert stored.next_run == _NEXT_SLOT
    assert stored.last_summary == "digest ready"
    assert deliver.records == [("slack", "digest ready")]


@pytest.mark.parametrize("paused", [True, False], ids=["told", "not told yet"])
async def test_an_edit_opened_before_a_one_off_ran_does_not_run_it_again(
    tmp_path: Path, workspace: Path, paused: bool
) -> None:
    """What the window sends for a time nobody changed: none, whatever it knows of the run."""
    save_job(tmp_path, _job(workspace, cadence=None))
    await _tick(tmp_path, lambda: None)
    fixed = "only the unread ones"
    Daemon(data_dir=tmp_path)._save_job_record(
        SaveJob(id="inbox", instruction=fixed, cadence="", deliver_to="window", paused=paused)
    )
    again = await _tick(tmp_path, lambda: pytest.fail("it ran a second time"))
    [stored] = list_jobs(tmp_path)
    assert (stored.instruction, stored.next_run, again.records) == (fixed, None, [])


@pytest.mark.parametrize("ok", [True, False])
async def test_a_new_time_set_during_the_run_is_not_moved_or_retried(
    tmp_path: Path, workspace: Path, ok: bool
) -> None:
    save_job(tmp_path, _job(workspace, cadence=None, retries=2))
    await _tick(
        tmp_path,
        lambda: _edit(tmp_path, next_run=_MOVED),
        TurnResult("timed out", ok=ok, error_code=None if ok else "timeout"),
    )
    [stored] = list_jobs(tmp_path)
    assert (stored.next_run, stored.paused, stored.attempt) == (_MOVED, False, 0)
    assert stored.last_status == ("ok" if ok else "failed")


async def test_a_job_deleted_during_a_scheduled_run_stays_deleted(
    tmp_path: Path, workspace: Path
) -> None:
    save_job(tmp_path, _job(workspace, then="follow"))
    save_job(tmp_path, _job(workspace, id="follow", cadence=None, next_run=_MOVED))
    deliver = await _tick(tmp_path, lambda: delete_job(tmp_path, "inbox"))
    assert [job.id for job in list_jobs(tmp_path)] == ["follow"]
    assert not history_path(tmp_path, "inbox").exists()
    # The run itself finished, so its channel still hears it, as after Run
    # now. What was to follow it does not start.
    assert deliver.records == [("window", "digest ready")]
    assert list_runs(tmp_path, "follow") == []


async def test_a_pause_during_a_run_that_waits_for_approval_stays(
    tmp_path: Path, workspace: Path
) -> None:
    save_job(tmp_path, _job(workspace))
    await _tick(
        tmp_path,
        lambda: _edit(tmp_path, paused=True, instruction="changed"),
        TurnResult("run a command", session_id="sess-1", waiting=True),
    )
    [stored] = list_jobs(tmp_path)
    assert (stored.paused, stored.instruction) == (True, "changed")
    assert (stored.last_status, stored.parked_session_id) == ("waiting", "sess-1")
    assert stored.next_run == _NEXT_SLOT


# ── A deleted job can be brought back ─────────────────────────────────


def test_a_deleted_job_comes_back_as_it_was(tmp_path: Path, workspace: Path) -> None:
    save_job(tmp_path, _job(workspace, id="first", then="inbox"))
    save_job(tmp_path, _job(workspace, paused=True))
    save_job(tmp_path, _job(workspace, id="last"))
    before = list_jobs(tmp_path)
    assert restorable_jobs(tmp_path) == []
    delete_job(tmp_path, "inbox")
    assert restorable_jobs(tmp_path) == ["inbox"]
    assert restore_job(tmp_path, "inbox") is not None
    # Same place in the list, same pause, and the job that ran it next does again.
    assert list_jobs(tmp_path) == before
    assert restorable_jobs(tmp_path) == []
    assert restore_job(tmp_path, "inbox") is None


async def test_its_history_comes_back_with_the_run_that_ended_meanwhile(
    tmp_path: Path, workspace: Path
) -> None:
    save_job(tmp_path, _job(workspace))
    await _tick(tmp_path, lambda: None, TurnResult("first"))
    _edit(tmp_path, next_run=_SLOT)
    await _tick(tmp_path, lambda: delete_job(tmp_path, "inbox"), TurnResult("second"))
    # Nothing of a deleted job is on the disk.
    assert list_runs(tmp_path, "inbox") == []
    assert not history_path(tmp_path, "inbox").exists()
    restored = restore_job(tmp_path, "inbox")
    assert restored is not None
    # Not the slot that already ran, or it would run a second time.
    assert restored.next_run == _NEXT_SLOT
    assert restored.last_summary == "second"
    assert [run.summary for run in list_runs(tmp_path, "inbox")] == ["second", "first"]


def test_a_job_restored_before_its_runs_line_is_written_keeps_the_line(
    tmp_path: Path, workspace: Path
) -> None:
    save_job(tmp_path, _job(workspace))

    def line(summary: str) -> None:
        append_run(
            tmp_path,
            "inbox",
            started_at=_NOW,
            scheduled_for=None,
            trigger="manual",
            status="ok",
            summary=summary,
            session_id=None,
            deleted=True,
        )

    delete_job(tmp_path, "inbox")
    assert restore_job(tmp_path, "inbox") is not None
    line("ended while it was deleted")
    assert [run.summary for run in list_runs(tmp_path, "inbox")] == ["ended while it was deleted"]
    # A new job under the id does not get the old one's line.
    delete_job(tmp_path, "inbox")
    save_job(tmp_path, _job(workspace))
    line("not this job's")
    assert list_runs(tmp_path, "inbox") == []


async def test_an_approval_answered_while_deleted_does_not_hold_it_after(
    tmp_path: Path, workspace: Path
) -> None:
    save_job(tmp_path, _job(workspace, parked_session_id="gone", parked_started_at=_SLOT))
    delete_job(tmp_path, "inbox")
    session = Session(str(workspace))
    session.id = "gone"
    await session.cancel()
    await follow_parked(tmp_path, "inbox", session, _SLOT, RecordingDeliver())
    assert not history_path(tmp_path, "inbox").exists()
    restored = restore_job(tmp_path, "inbox")
    assert restored is not None
    assert restored.parked_session_id is None


def test_a_link_that_would_now_loop_or_dangle_is_not_brought_back(
    tmp_path: Path, workspace: Path
) -> None:
    save_job(tmp_path, _job(workspace, id="a", then="b"))
    save_job(tmp_path, _job(workspace, id="b", then="c"))
    save_job(tmp_path, _job(workspace, id="c"))
    delete_job(tmp_path, "b")
    delete_job(tmp_path, "c")
    restored = restore_job(tmp_path, "b")
    assert restored is not None
    assert restored.then is None
    delete_job(tmp_path, "b")
    first = get_job(tmp_path, "a")
    assert first is not None
    save_job(tmp_path, first.model_copy(update={"then": None}))
    save_job(tmp_path, _job(workspace, id="d", then="a"))
    assert restore_job(tmp_path, "b") is not None
    links = {job.id: job.then for job in list_jobs(tmp_path)}
    assert links == {"a": "b", "b": None, "d": "a"}


def test_a_job_saved_again_under_a_deleted_id_is_the_one_kept(
    tmp_path: Path, workspace: Path
) -> None:
    save_job(tmp_path, _job(workspace))
    delete_job(tmp_path, "inbox")
    save_job(tmp_path, _job(workspace, instruction="the newer one"))
    assert restorable_jobs(tmp_path) == []
    assert restore_job(tmp_path, "inbox") is None
    assert [job.instruction for job in list_jobs(tmp_path)] == ["the newer one"]


# ── The engine: Running, Stop, one job, Undo ──────────────────────────


def _daemon(tmp_path: Path, script: Script) -> tuple[Daemon, list[dict[str, Any]]]:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    daemon = Daemon(data_dir=data, provider=MockProvider(default=script))
    daemon.config = make_config()
    sent: list[dict[str, Any]] = []

    async def capture(payload: str, **_audience: object) -> int:
        sent.append(json.loads(payload))
        return 1

    daemon.ws_server.broadcast = capture  # type: ignore[method-assign]
    return daemon, sent


async def _handle(daemon: Daemon, message: dict[str, Any]) -> dict[str, Any]:
    raw = await daemon._handle_message(json.dumps(message), None)
    assert raw is not None
    parsed: dict[str, Any] = json.loads(raw)
    return parsed


async def _until(check: Callable[[], bool]) -> None:
    for _ in range(1000):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it never came")


_SLOW = Script(kind="stream", content="one two three four five six", chunk_delay=5)


async def test_a_run_started_by_the_clock_says_running(tmp_path: Path, workspace: Path) -> None:
    daemon, sent = _daemon(tmp_path, Script(kind="stream", content="done"))
    save_job(daemon.data_dir, _job(workspace, then="follow"))
    save_job(
        daemon.data_dir, _job(workspace, id="follow", cadence="every 1 day", next_run=_NEXT_SLOT)
    )
    await daemon.run_due_jobs(_NOW)
    # Each start is pushed, the follow-on's too, and only the job whose
    # turn is under way reads as running.
    assert [[job["id"] for job in event["jobs"] if job["running"]] for event in sent] == [
        ["inbox"],
        ["follow"],
        [],
    ]
    await daemon._shutdown()


@pytest.mark.parametrize("by_clock", [True, False])
async def test_stop_ends_the_run(tmp_path: Path, workspace: Path, by_clock: bool) -> None:
    daemon, _ = _daemon(tmp_path, _SLOW)
    save_job(daemon.data_dir, _job(workspace, retries=2, then="follow"))
    save_job(
        daemon.data_dir, _job(workspace, id="follow", cadence="every 1 day", next_run=_NEXT_SLOT)
    )
    run: Awaitable[Any]
    if by_clock:
        run = asyncio.create_task(daemon.run_due_jobs(_NOW))
    else:
        await _handle(daemon, {"type": "run_job", "job_id": "inbox"})
        run = daemon._tasks[-1]
    await _until(lambda: any(s.turn_in_flight for s in daemon.session_registry._sessions.values()))
    reply = await _handle(daemon, {"type": "stop_job", "job_id": "inbox"})
    row = next(job for job in reply["jobs"] if job["id"] == "inbox")
    assert reply["type"] == "job_list"
    assert (row["running"], row["stopping"]) in {(True, True), (False, False)}
    async with asyncio.timeout(4):  # well inside the reply it cut short
        await run
    stored = get_job(daemon.data_dir, "inbox")
    assert stored is not None
    assert stored.last_status == "failed"
    assert (stored.last_summary or "").endswith("stopped before it finished")
    # A stopped run is not tried again and what follows it does not start.
    assert (stored.attempt, stored.next_run) == (0, _NEXT_SLOT if by_clock else _SLOT)
    assert list_runs(daemon.data_dir, "follow") == []
    # Its chat stays, and can go on.
    assert stored.last_session_id is not None
    session = daemon.session_registry.get(stored.last_session_id)
    assert session is not None
    assert session.state == "running"
    listed = await _handle(daemon, {"type": "list_jobs"})
    assert [job["running"] or job["stopping"] for job in listed["jobs"]] == [False, False]
    await daemon._shutdown()


async def test_a_stop_before_the_chat_is_open_still_ends_the_run(
    tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon, _ = _daemon(tmp_path, _SLOW)
    save_job(daemon.data_dir, _job(workspace))
    opening, go_on = asyncio.Event(), asyncio.Event()
    start = daemon._start_session

    async def slow_start(*args: Any, **kwargs: Any) -> str | None:
        opening.set()
        await go_on.wait()
        return await start(*args, **kwargs)

    monkeypatch.setattr(daemon, "_start_session", slow_start)
    run = asyncio.create_task(daemon.run_due_jobs(_NOW))
    await opening.wait()
    reply = await _handle(daemon, {"type": "stop_job", "job_id": "inbox"})
    assert reply["jobs"][0]["stopping"] is True
    go_on.set()
    async with asyncio.timeout(4):
        await run
    stored = get_job(daemon.data_dir, "inbox")
    assert stored is not None
    assert stored.last_summary == "stopped before it finished"
    await daemon._shutdown()


async def test_ending_the_runs_chat_ends_the_run(tmp_path: Path, workspace: Path) -> None:
    daemon, _ = _daemon(tmp_path, _SLOW)
    save_job(daemon.data_dir, _job(workspace))
    run = asyncio.create_task(daemon.run_due_jobs(_NOW))
    await _until(lambda: any(s.turn_in_flight for s in daemon.session_registry._sessions.values()))
    [session_id] = daemon.session_registry._sessions
    await daemon.session_registry.cancel(session_id)
    async with asyncio.timeout(4):
        await run
    stored = get_job(daemon.data_dir, "inbox")
    assert stored is not None
    assert stored.last_summary == "stopped before it finished"
    await daemon._shutdown()


async def test_a_stop_with_nothing_running_is_ignored(tmp_path: Path, workspace: Path) -> None:
    daemon, _ = _daemon(tmp_path, _SLOW)
    save_job(daemon.data_dir, _job(workspace))
    reply = await _handle(daemon, {"type": "stop_job", "job_id": "inbox"})
    assert reply["type"] == "job_list"
    assert (reply["jobs"][0]["running"], reply["jobs"][0]["stopping"]) == (False, False)
    await daemon._shutdown()


async def test_the_parent_is_not_running_while_its_follow_on_runs() -> None:
    guard = InFlight()
    assert guard.claim("parent")
    guard.turn_over("parent")
    assert guard.running("parent") is False
    # Still claimed: the tick must not start it again until the chain ends.
    assert guard.claim("parent") is False


async def test_the_same_create_sent_twice_makes_one_job(tmp_path: Path, workspace: Path) -> None:
    daemon, _ = _daemon(tmp_path, _SLOW)
    create = {
        "type": "save_job",
        "id": "0b9b7f0e-6f43-4d8e-9d58-3d0f5f0b8b11",
        "workspace": str(workspace),
        "instruction": "summarize the inbox",
        "cadence": "every 1 hour",
        "deliver_to": "window",
    }
    for _ in range(2):
        reply = await _handle(daemon, create)
        assert reply["type"] == "job_list"
        assert [job["id"] for job in reply["jobs"]] == [create["id"]]
    await daemon._shutdown()


async def test_undo_of_a_delete_over_the_wire(tmp_path: Path, workspace: Path) -> None:
    daemon, _ = _daemon(tmp_path, _SLOW)
    save_job(daemon.data_dir, _job(workspace))
    deleted = await _handle(daemon, {"type": "delete_job", "job_id": "inbox"})
    assert (deleted["jobs"], deleted["restorable"]) == ([], ["inbox"])
    back = await _handle(daemon, {"type": "restore_job", "job_id": "inbox"})
    assert [job["id"] for job in back["jobs"]] == ["inbox"]
    assert back["restorable"] == []
    again = await _handle(daemon, {"type": "restore_job", "job_id": "inbox"})
    assert (again["type"], again["code"]) == ("error", "job_not_found")
    await daemon._shutdown()


# ── The slot is written down before the run (TD-5579) ─────────────────


async def _never(_workspace: Path, _message: str) -> TurnResult:
    raise AssertionError("the job ran again")


def _folders(root: Path) -> list[Path]:
    return [root, *(item for item in root.rglob("*") if item.is_dir())]


@pytest.mark.skipif(sys.platform == "win32" or not os.geteuid(), reason="needs folder modes")
async def test_a_job_whose_row_cannot_be_saved_does_not_run_again_and_again(
    tmp_path: Path, workspace: Path
) -> None:
    """A folder that takes no files stands in for a full disk: it ran on every tick."""
    save_job(tmp_path, _job(workspace, deliver_to="slack"))
    deliver, guard, runs = RecordingDeliver(), InFlight(), 0

    async def turn(_workspace: Path, _message: str) -> TurnResult:
        nonlocal runs
        runs += 1
        return TurnResult("digest ready", session_id="sess-1")

    for folder in _folders(tmp_path):
        folder.chmod(0o555)
    try:
        for _ in range(3):
            await run_due_jobs(tmp_path, _NOW, run_turn=turn, deliver=deliver, in_flight=guard)
    finally:
        for folder in _folders(tmp_path):
            folder.chmod(0o755)
    assert runs == 0
    [(channel, line)] = deliver.records
    assert channel == "slack" and "cannot save" in line and "Permission denied" in line

    # There is room again: the slot was not used up.
    await run_due_jobs(tmp_path, _NOW, run_turn=turn, deliver=deliver, in_flight=guard)
    assert runs == 1
    [stored] = list_jobs(tmp_path)
    assert (stored.next_run, stored.last_summary) == (_NEXT_SLOT, "digest ready")


@pytest.mark.skipif(sys.platform == "win32" or not os.geteuid(), reason="needs folder modes")
@pytest.mark.parametrize(
    ("grace", "attempt", "end"),
    [
        (None, 0, "It runs once there is room"),
        ("2 hours", 0, "unless it is then more than 2 hours late: then this run is skipped"),
        (5400, 0, "unless it is then more than 90 minutes late: then this run is skipped"),
        ("1 day", 0, "unless it is then more than 1 day late: then this run is skipped"),
        # The later try of a run is never skipped for being late.
        ("2 hours", 1, "It runs once there is room"),
    ],
)
async def test_the_message_of_a_full_disk_says_when_the_job_is_skipped_instead(
    tmp_path: Path, workspace: Path, grace: str | int | None, attempt: int, end: str
) -> None:
    """TD-5605: "It runs once there is room" was not so for a job with "If late" set."""
    save_job(tmp_path, _job(workspace, deliver_to="slack", grace=grace, attempt=attempt))
    deliver = RecordingDeliver()
    for folder in _folders(tmp_path):
        folder.chmod(0o555)
    try:
        await run_due_jobs(tmp_path, _NOW, run_turn=_never, deliver=deliver)
    finally:
        for folder in _folders(tmp_path):
            folder.chmod(0o755)
    [(_, line)] = deliver.records
    assert line.endswith(end)


@pytest.mark.parametrize("cadence", ["every 1 hour", None], ids=["recurring", "one-off"])
async def test_a_run_that_never_ended_is_not_started_again_and_the_card_says_so(
    tmp_path: Path, workspace: Path, cadence: str | None
) -> None:
    save_job(tmp_path, _job(workspace, cadence=cadence))
    during: list[str] = []
    await _tick(tmp_path, lambda: during.append(jobs_path(tmp_path).read_text()))
    # What a kill in the middle of the run leaves behind.
    jobs_path(tmp_path).write_text(during[0])
    history_path(tmp_path, "inbox").unlink()

    deliver = RecordingDeliver()
    for _ in range(2):
        await run_due_jobs(tmp_path, _NOW, run_turn=_never, deliver=deliver)
    [stored] = list_jobs(tmp_path)
    assert stored.next_run == (_NEXT_SLOT if cadence else None)
    assert stored.last_status == "failed"
    assert stored.last_summary is not None and "cut off" in stored.last_summary
    [run] = list_runs(tmp_path, "inbox")
    assert (run.status, run.scheduled_for) == ("failed", _SLOT)
    [(_channel, line)] = deliver.records
    assert "cut off" in line


async def test_a_run_the_engine_quit_on_is_still_due(tmp_path: Path, workspace: Path) -> None:
    """Quitting the app during a run: the job runs at the next start, as before."""
    save_job(tmp_path, _job(workspace))
    began = asyncio.Event()

    async def turn(_workspace: Path, _message: str) -> TurnResult:
        began.set()
        await asyncio.Event().wait()
        raise AssertionError("never set")

    tick = asyncio.create_task(
        run_due_jobs(tmp_path, _NOW, run_turn=turn, deliver=RecordingDeliver())
    )
    await began.wait()
    tick.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tick
    await _tick(tmp_path, lambda: None)
    assert list_jobs(tmp_path)[0].last_summary == "digest ready"


async def test_a_pause_sent_while_the_result_goes_out_does_not_run_it_twice(
    tmp_path: Path, workspace: Path
) -> None:
    """TD-5543: a phone of an older version sends back the time its row showed."""
    save_job(tmp_path, _job(workspace))
    runs = 0

    async def turn(_workspace: Path, _message: str) -> TurnResult:
        nonlocal runs
        runs += 1
        return TurnResult("digest ready", session_id="sess-1")

    def save(*, next_run: str | None, paused: bool) -> Job:
        current = get_job(tmp_path, "inbox")
        assert current is not None
        edited = apply_job_edit(
            current,
            workspace=None,
            instruction=None,
            cadence=None,
            next_run=next_run,
            deliver_to=None,
            paused=paused,
            timezone=None,
            known_workspaces=[],
            preset=None,
            engine=None,
            known_presets={},
            grace=None,
            retries=None,
            retry_delay=None,
        )
        return save_job(tmp_path, edited)

    class PausedMeanwhile(RecordingDeliver):
        async def __call__(self, channel: DeliverTo, summary: str) -> None:
            assert save(next_run=_SLOT, paused=True).next_run == _NEXT_SLOT

    await run_due_jobs(tmp_path, _NOW, run_turn=turn, deliver=PausedMeanwhile())
    save(next_run=_SLOT, paused=False)
    await run_due_jobs(tmp_path, _NOW, run_turn=turn, deliver=RecordingDeliver())
    assert runs == 1
    # A later time is a new one.
    assert save(next_run=_MOVED, paused=False).next_run == _MOVED
