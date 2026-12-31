"""Start one job after another ends ok (TD-3817).

``then`` is another job's id. A scheduled run that ends ok, including one
that succeeded on a later try, and Run now, start that job once. The
child's cadence and next run stay where they are: this fire is not its
slot. A failure, a skipped slot, a day blocked on a local calendar, and a
run parked on an approval card do not start it. Approving that card
later does not start it either: the park settles on its own path, and
only a runner success walks ``then``.
A chain may be longer than one link. The save refuses a cycle. A run
stops after five follow-ons so a long chain cannot hold the tick open.

The child's own retry and grace apply to its slot, not to this fire.
That matches Run now. This module imports the runner at load time. The
runner imports this module only from the function that runs after an ok
result, so the two modules do not load each other.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from ..data_writes import write_off_loop
from ..logging import get_logger
from .email_delivery import deliver_job
from .history import append_run
from .models import CutRun, Job, JobValidationError
from .park import ParkHook, park_run
from .runner import Deliver, InFlight, TurnFn, TurnResult, _turn_result, stamp_run
from .schedule import record_run
from .slot import marks_run
from .store import get_job, transform_job

log = get_logger("tstd.scheduler.chain")

# Five follow-on starts from the run that succeeded. The sixth is not
# started and is not recorded: the link is still valid, it is just past
# what one fire will walk.
CHAIN_DEPTH = 5
MISSED_PAUSED = "paused"
MISSED_RUNNING = "already running"


def chain_note(parent_id: str) -> str:
    """History note that names the job whose ok run started this one."""
    return f"after {parent_id}"


def require_chain(jobs: list[Job], job: Job) -> None:
    """Refuse a missing follow-on and a cycle. Does not write.

    Called when the user sets ``then``. A receipt stamp does not call
    this: the runner must be able to save a row whose follow-on was
    removed in the same moment. Pause omits the field and does not call
    this either, so a hand-edited loop can still be paused.
    """
    target = job.then
    if target is None:
        return
    links: dict[str, str | None] = {item.id: item.then for item in jobs}
    links[job.id] = target
    if target not in links:
        raise JobValidationError.about("then", f"no job {target!r}")
    path = _cycle(links, job.id)
    if path is not None:
        loop = " → ".join(path)
        raise JobValidationError(loop, {"then": f"These jobs would start each other: {loop}"})


def _cycle(links: Mapping[str, str | None], start: str) -> list[str] | None:
    seen: list[str] = []
    current: str | None = start
    while current is not None:
        if current in seen:
            return [*seen[seen.index(current) :], current]
        seen.append(current)
        current = links.get(current)
    return None


async def follow_chain(
    data_dir: Path,
    parent: Job,
    now: datetime,
    *,
    depth: int,
    run_turn: TurnFn,
    deliver: Deliver,
    in_flight: InFlight | None,
    on_parked: ParkHook | None,
) -> None:
    """Start ``parent.then`` once, then its follow-on, up to the depth cap.

    ``depth`` is how many follow-ons have already started from the run
    that succeeded. Zero is that run itself.
    """
    if depth >= CHAIN_DEPTH or not parent.then:
        return
    child = await asyncio.to_thread(get_job, data_dir, parent.then)
    if child is None:
        return
    if in_flight is not None:
        # The parent's own turn is done. It stays claimed until the chain
        # ends, but its card must not offer to stop the child's run.
        in_flight.turn_over(parent.id)
    note = chain_note(parent.id)
    if child.paused:
        await _record_miss(data_dir, child, now, MISSED_PAUSED, note, deliver)
        return
    if in_flight is not None and not in_flight.claim(child.id):
        await _record_miss(data_dir, child, now, MISSED_RUNNING, note, deliver)
        return
    try:
        await run_linked(
            data_dir,
            child,
            now,
            note=note,
            depth=depth + 1,
            run_turn=run_turn,
            deliver=deliver,
            in_flight=in_flight,
            on_parked=on_parked,
        )
    finally:
        if in_flight is not None:
            in_flight.release(child.id)


async def run_linked(
    data_dir: Path,
    child: Job,
    now: datetime,
    *,
    note: str,
    depth: int,
    run_turn: TurnFn,
    deliver: Deliver,
    in_flight: InFlight | None,
    on_parked: ParkHook | None,
    joins: CutRun | None = None,
) -> None:
    """One chained fire. The schedule is not moved. Ok continues the chain.

    *joins* is such a fire that a restart cut (cut.py).
    """
    opened = marks_run(data_dir, child.id, now, trigger="chained", note=note, depth=depth)
    result = await _turn_result(child, run_turn, in_flight, opened=opened, joins=joins)
    if result.waiting and result.session_id:
        # A parked follow-on is not an ok end, so its own ``then`` waits.
        started = await park_run(
            data_dir,
            child,
            now,
            session_id=result.session_id,
            summary=result.summary,
            advance=False,
            trigger="chained",
            scheduled_for=None,
            deliver=deliver,
            note=note,
        )
        if on_parked is not None:
            on_parked(child.id, result.session_id, started)
        return
    if result.waiting:
        result = TurnResult(summary=result.summary or "a tool call", ok=False)
    stamped = await stamp_run(data_dir, child.id, now, result)
    recorded = await write_off_loop(
        append_run,
        data_dir,
        child.id,
        started_at=now,
        scheduled_for=None,
        trigger="chained",
        status="ok" if result.ok else "failed",
        outcome=result.outcome,
        card=result.card,
        summary=result.summary,
        session_id=result.session_id,
        note=note,
        deleted=stamped is None,
    )
    # A job deleted during its turn still says how the turn ended, as a run
    # that was not chained does. Its row is not written back.
    await deliver_job(
        deliver,
        data_dir,
        stamped,
        (stamped or child).deliver_to,
        result.summary,
        now,
        body=result.report,
        card=result.card,
        started_at=recorded.started_at,
    )
    if stamped is not None and result.starts_next:
        log.info(
            "scheduled chain continued",
            extra={"extra_fields": {"job_id": child.id, "depth": depth}},
        )
        await follow_chain(
            data_dir,
            stamped,
            now,
            depth=depth,
            run_turn=run_turn,
            deliver=deliver,
            in_flight=in_flight,
            on_parked=on_parked,
        )


async def _record_miss(
    data_dir: Path,
    child: Job,
    now: datetime,
    reason: str,
    note: str,
    deliver: Deliver,
) -> None:
    """One missed chained start. The child's slot stays where it is."""

    def miss(current: Job) -> Job:
        return record_run(current, now, status="missed", summary=reason, session_id=None)

    fresh = await write_off_loop(transform_job, data_dir, child.id, miss)
    if fresh is None:
        return
    recorded = await write_off_loop(
        append_run,
        data_dir,
        fresh.id,
        started_at=now,
        scheduled_for=None,
        trigger="chained",
        status="missed",
        summary=reason,
        session_id=None,
        note=note,
    )
    log.info(
        "scheduled chain missed",
        extra={"extra_fields": {"job_id": fresh.id, "reason": reason}},
    )
    await deliver_job(
        deliver,
        data_dir,
        fresh,
        fresh.deliver_to,
        reason,
        now,
        body=reason,
        started_at=recorded.started_at,
    )
