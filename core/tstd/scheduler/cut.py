"""A run that a stop of TST Desk cut goes on in its own chat (TD-5587).

While a run's turn works, the job's row says in which chat (``Job.running``). It is
written once the chat is open, before its message is sent (``slot.marks_run``), and goes
with the run's receipt or when the run parks. The next start finds it before the first
tick, waits for the turn, which goes on by itself, and settles the run as if nothing had
been in between: the same start, the same slot, what is left of its time.

A turn that cannot go on was closed when its chat came back, and its run is closed as
before there was the mark (``slot.take_slot``). An older version drops the mark, and does
that with every run.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

from ..data_writes import write_off_loop
from ..logging import get_logger
from ..server_wait import FirstToWait
from .chain import run_linked
from .line import JobTurn
from .models import CutRun, Job
from .park import ParkHook
from .runner import JOB_TURN, Deliver, InFlight, TurnFn, run_manual_job, use_slot
from .schedule import parse_next_run
from .store import list_jobs, transform_job

log = get_logger("tstd.scheduler.cut")


def run_chats(data_dir: Path) -> list[str]:
    """The chats that a job's run works in, or waits in for the person."""
    jobs = list_jobs(data_dir)
    parked = [job.parked_session_id for job in jobs if job.parked_session_id]
    return [*parked, *(job.running.session_id for job in jobs if job.running is not None)]


def job_of_chat(data_dir: Path, session_id: str) -> Job | None:
    """The job whose run works in this chat, or waits in it for the person."""
    for job in list_jobs(data_dir):
        if job.parked_session_id == session_id or works_in(job, session_id):
            return job
    return None


def works_in(job: Job, session_id: str) -> bool:
    return job.running is not None and job.running.session_id == session_id


async def take_cut_runs(
    data_dir: Path, goes_on: Callable[[str], bool], in_flight: InFlight
) -> list[Job]:
    """The jobs whose cut run *goes_on* in its chat, claimed. Before the first tick, which
    would start them anew. The mark of any other run goes."""
    taken: list[Job] = []
    for job in await asyncio.to_thread(list_jobs, data_dir):
        run = job.running
        if run is None:
            continue
        if not goes_on(run.session_id):
            await _save(data_dir, job.id, run, {"running": None})
        elif in_flight.claim(job.id):
            taken.append(job)
    return taken


async def forget_cut_runs(data_dir: Path, in_flight: InFlight) -> None:
    """All work is stopped (TD-5603): a cut run that nobody has taken up yet stays as it is.
    One that is *in_flight* gets its receipt from the Stop of its turn."""
    for job in await asyncio.to_thread(list_jobs, data_dir):
        if job.running is not None and not in_flight.running(job.id):
            await _save(data_dir, job.id, job.running, {"running": None})


async def join_cut_runs(
    data_dir: Path,
    jobs: list[Job],
    *,
    run_turn: TurnFn,
    deliver: Deliver,
    in_flight: InFlight,
    on_parked: ParkHook,
) -> None:
    """Wait for the runs of *jobs* (:func:`take_cut_runs`) and settle each."""
    first = FirstToWait()

    async def join(job: Job, run: CutRun) -> None:
        now = parse_next_run(run.started_at)
        try:
            if run.trigger == "schedule":
                async with JobTurn(in_flight.line, first) as turn:
                    JOB_TURN.set(turn)  # this task's own
                    # A quit gives the slot back, for a run that cannot go on.
                    await _save(data_dir, job.id, run, {"used_slot": run.slot, "run_open": True})
                    await use_slot(
                        data_dir,
                        # A new time that the person set meanwhile stays theirs.
                        job.model_copy(update={"next_run": run.slot}),
                        now,
                        run_turn,
                        deliver,
                        on_parked=on_parked,
                        in_flight=in_flight,
                        joins=run,
                    )
            elif run.trigger == "manual":
                await run_manual_job(
                    data_dir,
                    job,
                    now,
                    run_turn=run_turn,
                    deliver=deliver,
                    on_parked=on_parked,
                    in_flight=in_flight,
                    joins=run,
                )
            else:
                await run_linked(
                    data_dir,
                    job,
                    now,
                    note=run.note or "",
                    depth=run.depth,
                    run_turn=run_turn,
                    deliver=deliver,
                    in_flight=in_flight,
                    on_parked=on_parked,
                    joins=run,
                )
        except Exception:
            log.exception("a cut run was not settled", extra={"extra_fields": {"job_id": job.id}})
        finally:
            in_flight.release(job.id)
        await in_flight.changed()

    async with asyncio.TaskGroup() as runs:
        for job in jobs:
            if job.running is not None:
                runs.create_task(join(job, job.running))


async def _save(data_dir: Path, job_id: str, run: CutRun, changes: dict[str, object]) -> None:
    """Change the job's row while it still names *run*. A disk that is full changes nothing."""
    try:
        await write_off_loop(
            transform_job,
            data_dir,
            job_id,
            lambda current: current.model_copy(update=changes) if current.running == run else None,
        )
    except OSError:
        log.exception("a cut run was not saved", extra={"extra_fields": {"job_id": job_id}})
