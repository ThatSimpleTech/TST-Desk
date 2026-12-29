"""A slot is written down as used before its run begins (TD-5579).

The row moved to its next time only after the run. When that could not be
saved, as on a full disk, the job was still due, so it ran again on every
tick. Now the time a run is for is on disk before the run (``used_slot``).
A slot that cannot be written down does not run, and one whose run never
ended (``run_open``) is closed instead of started again. The cost: a run cut short
by a crash is not repeated by itself, and the job's card says so.

``edit.py`` reads the same mark: a time the last run already used is not a
new one, whoever sends it back.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from ..data_writes import write_off_loop
from ..logging import get_logger
from .email_delivery import DeliverFn, deliver_job
from .grace import grace_words
from .history import append_run
from .models import Job
from .retry import settle_scheduled
from .schedule import record_run, same_schedule
from .store import transform_job

log = get_logger("tstd.scheduler.slot")

#: The card and the message of a run that never ended.
CUT_OFF = (
    "cut off: TST Desk stopped, or could not save, before this run ended, so what came of it "
    "is not known. It is not started again for this time"
)
#: The message when the slot could not be written down.
NOT_SAVED = (
    "not run: TST Desk cannot save to its data folder ({error}), so this run would start again "
    "and again. It runs once there is room"
)
#: And of a job with "If late" set (TD-5605).
IF_LATE = ", unless it is then more than {late} late: then this run is skipped"


def began(job: Job) -> bool:
    """Whether a run for the time the job is due at began and never ended."""
    return job.run_open and job.used_slot == job.next_run


async def take_slot(
    data_dir: Path, job: Job, now: datetime, deliver: DeliverFn, told: set[tuple[str, str | None]]
) -> bool:
    """Write down that this run uses the job's slot. False when it may not run.

    *told* holds the slots whose person already heard that saving fails.
    """
    used = began(job)
    try:
        if used:
            await _close(data_dir, job, now, deliver)
            return False
        noted = await write_off_loop(
            transform_job,
            data_dir,
            job.id,
            lambda current: (
                current.model_copy(update={"used_slot": job.next_run, "run_open": True})
                if same_schedule(current, job)
                else None
            ),
        )
    except OSError as error:
        log.exception("scheduled slot not saved", extra={"extra_fields": {"job_id": job.id}})
        if (job.id, job.next_run) not in told:
            told.add((job.id, job.next_run))
            line = CUT_OFF if used else NOT_SAVED.format(error=error.strerror or error)
            if not used and job.grace is not None and job.attempt == 0:
                line += IF_LATE.format(late=grace_words(job.grace))
            await deliver_job(deliver, data_dir, job, job.deliver_to, line, now)
        return False
    return noted is not None


async def give_back(data_dir: Path, job: Job) -> None:
    """The engine quits during the run: the slot is due again at the next start."""
    await write_off_loop(
        transform_job,
        data_dir,
        job.id,
        lambda current: current.model_copy(update={"run_open": False}),
    )


async def _close(data_dir: Path, job: Job, now: datetime, deliver: DeliverFn) -> None:
    """A run took this slot and never ended: go on to the next one, and say so."""
    settled = settle_scheduled(job, now, ok=False, reason=None, summary=CUT_OFF)
    stamped = await write_off_loop(
        transform_job,
        data_dir,
        job.id,
        lambda current: (
            record_run(
                current.model_copy(update={**settled.updates, "run_open": False}),
                now,
                status="failed",
                summary=settled.receipt,
                session_id=None,
            )
            if same_schedule(current, job)
            else None
        ),
    )
    if stamped is None:
        return
    recorded = await write_off_loop(
        append_run,
        data_dir,
        job.id,
        started_at=now,
        scheduled_for=job.next_run,
        trigger="schedule",
        status="failed",
        summary=CUT_OFF,
        session_id=None,
        attempt=settled.attempt,
        attempts=settled.attempts,
    )
    await deliver_job(
        deliver,
        data_dir,
        stamped,
        stamped.deliver_to,
        settled.receipt,
        now,
        started_at=recorded.started_at,
    )
