"""Wake due jobs, run one in-process turn, deliver once (TD-3804).

Execution is the same path ``tst run`` uses — open a workspace session
and enqueue one user message — against the live daemon. It does not
spawn a nested process. Caps and the classifier stay on that session.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Literal, NamedTuple, Protocol

from .. import folder_trust
from ..approval_record import TST_DESK, Approver
from ..config import ModelConfig
from ..data_writes import write_off_loop
from ..local_time import sent_now
from ..logging import get_logger
from ..protocol import CardState, ChatPermissions, TurnComplete, TurnOutcome, UserTurn
from ..reply_retry import shown_deltas
from ..server_wait import FirstToWait
from ..session import QueuedUserMessage, Session
from ..turn_card import below_title
from ..turn_outcome import CHECKS, NAMED_ONLY
from .calendar import begin_tick, consider_calendar, note_unreadable, skip_for_calendar
from .email_delivery import deliver_job, final_assistant_text
from .history import JobRun, append_run
from .late import skip_if_late
from .limit import (
    MAX_RUN_ERROR_CODE,
    STOPPED_ERROR_CODE,
    STOPPED_SUMMARY,
    run_limit_seconds,
    stop_summary,
)
from .line import JobLine, JobTurn
from .models import CutRun, DeliverTo, Job
from .park import (
    ParkHook,
    await_turn_or_approval,
    chat_ended,
    park_run,
    pending_tool_summary,
    skip_if_parked,
)
from .pin import (
    ScheduledPin,
    bind_scheduled_pin,
    current_scheduled_pin,
    reset_scheduled_pin,
    scheduled_run_block,
)
from .retry import ScheduledSettle, failure_reason, settle_scheduled
from .schedule import arm_cadence_job, as_utc, due_jobs, record_run, same_schedule
from .slot import began, give_back, marks_run, take_slot
from .store import get_job, list_jobs, save_job, transform_job

log = get_logger("tstd.scheduler.runner")

#: The due job's place in the line. None for Run now, which stands in none.
JOB_TURN: ContextVar[JobTurn | None] = ContextVar("tstd_scheduler_turn", default=None)


#: The one line a run's result carries when the folder was not trusted.
NOT_TRUSTED_NOTE = "project instructions not loaded: folder not trusted"
#: What a job sends when its only words were the line about its goal.
NO_REPORT = "the job ended without a report of its own"


@dataclass(frozen=True)
class TurnResult:
    """What one scheduled fire produced (TD-3807).

    ``run_turn`` may still return a bare ``str`` — every injected test fake
    does — which is read as a successful turn with no session to point at.
    """

    summary: str
    ok: bool = True
    session_id: str | None = None
    # Typed cause when ``ok`` is false (``connection_error``, ``auth_failed``).
    # The summary is for the receipt; the code is what a retry decision reads,
    # because the prose does not say ``context_overflow``.
    error_code: str | None = None
    # The session is on an approval card. Not a failure, and not a retry:
    # the runner returns without waiting out the turn budget (TD-3815).
    waiting: bool = False
    # Assistant text after the last tool call (TD-3820). None on a fake
    # that returned a string, and on a turn that produced no assistant
    # text. Email uses this; the receipt stays ``summary``.
    report: str | None = None
    # How the job ended, as its ``turn_complete`` says (TD-5521). None when
    # the turn was no job.
    outcome: TurnOutcome | None = None
    # The title of the card it ended with (TD-5607).
    card: CardState | None = None
    # It stopped with items of its list still open, where the loop has it
    # work them off (TD-5521). In the other modes an open item says nothing.
    left_open: bool = False

    @property
    def starts_next(self) -> bool:
        """Whether the job chained to this one starts now (TD-3817).

        Not after work left open: the next job would use what was never made.
        """
        return self.ok and not self.left_open


TurnFn = Callable[[Path, str], Awaitable["str | TurnResult"]]
SendFn = Callable[[DeliverTo, str], Awaitable[None]]
WindowFn = Callable[[str], Awaitable[None]]


@dataclass
class _Run:
    """One claimed job's run, for its card (TD-5533)."""

    #: Set by Stop, with who pressed it.
    stop_asked: asyncio.Event = field(default_factory=asyncio.Event)
    stopped_by: Approver = TST_DESK
    #: The turn ended; the claim is held while what follows it runs.
    over: bool = False


class InFlight:
    """Job ids with a turn underway. The tick and Run now share one.

    Both callers sit on the daemon's loop, and the turn is the await that
    lets the other in. The check and the insert have to be the same
    synchronous call: a gap would let two runs of one job overlap, and
    waiting out the overlap would hold up the jobs behind it.

    ``line`` is the due jobs' own, for all ticks (line.py). ``on_change``
    runs before each turn, however it was started, and after each due job,
    so an open window shows a run the clock began (TD-5533) and its end.
    """

    def __init__(self, on_change: Callable[[], Awaitable[None]] | None = None) -> None:
        self.line = JobLine()
        self._runs: dict[str, _Run] = {}
        #: Slots whose person heard that the engine cannot save (slot.py).
        self.told: set[tuple[str, str | None]] = set()
        self._on_change = on_change

    def __contains__(self, job_id: object) -> bool:
        return job_id in self._runs

    def claim(self, job_id: str) -> bool:
        """Own ``job_id``. False when a turn for it is already underway."""
        if job_id in self._runs:
            return False
        self._runs[job_id] = _Run()
        return True

    def release(self, job_id: str) -> None:
        self._runs.pop(job_id, None)

    @property
    def busy(self) -> bool:
        """Some job's turn runs, or what follows it, as the sending of its report."""
        return bool(self._runs)

    async def changed(self) -> None:
        if self._on_change is not None:
            await self._on_change()

    def turn_over(self, job_id: str) -> None:
        """The turn ended, and the claim goes on for what follows it."""
        run = self._runs.get(job_id)
        if run is not None:
            run.over = True

    def running(self, job_id: str) -> bool:
        run = self._runs.get(job_id)
        return run is not None and not run.over

    def stopping(self, job_id: str) -> bool:
        """Whether Stop was asked for and the turn has not ended yet."""
        return self.running(job_id) and self._runs[job_id].stop_asked.is_set()

    def stop_all(self, by: Approver = TST_DESK) -> None:
        for job_id in list(self._runs):
            self.stop(job_id, by)

    def stop(self, job_id: str, by: Approver = TST_DESK) -> None:
        """Ask for the run's turn to end. Nothing running is nothing to stop."""
        if self.running(job_id):
            run = self._runs[job_id]
            run.stopped_by = by
            run.stop_asked.set()

    async def carry_stop(self, job_id: str, session: Session) -> None:
        """Wait for Stop and hand it to the run's chat.

        The loop drops a Stop that lands before it has taken the message
        up, so this one waits until the turn is in the log.
        """
        run = self._runs[job_id]
        await run.stop_asked.wait()
        seen = session.event_log.last_seq
        while not any(isinstance(event, UserTurn) for event in session.event_log.all_events):
            seen = await session.event_log.wait_for_new_event(seen)
        await session.stop_turn(by=run.stopped_by)


class Deliver(Protocol):
    """One summary to one channel. Tests inject a mock."""

    async def __call__(self, channel: DeliverTo, summary: str) -> None: ...


class SessionHost(Protocol):
    """The in-process surface ``tst run`` uses: open workspace, enqueue."""

    config: ModelConfig

    async def _start_session(
        self,
        workspace_path: str,
        *,
        preset: str | None = None,
        engine: Literal["native", "grok"] | None = None,
        permissions: ChatPermissions = "ask",
    ) -> str | None: ...

    async def name_chat(self, session_id: str, words: str) -> None: ...

    @property
    def session_registry(self) -> object: ...


async def channel_notify(config: ModelConfig, channel: DeliverTo, summary: str) -> None:
    """Production Slack/ntfy POST. Window delivery stays on RecordingDeliver.

    ``Daemon`` uses this when no test injects ``notify_send``. Operational
    failures stay inside ``notify.*.send`` (logged, never raised, URL redacted).
    """
    if await _post(config, channel, summary) is False:
        # TD-5579: it was to say the ending too, so no alert did. One line of it
        # may still get through where the report does not.
        await _post(config, channel, summary.partition("\n")[0])


async def _post(config: ModelConfig, channel: DeliverTo, text: str) -> bool:
    if channel == "slack":
        from ..notify.slack import send as slack_send

        return await slack_send(config, text)
    if channel == "ntfy":
        from ..notify.ntfy import send as ntfy_send

        return await ntfy_send(config, text)
    return True


class RecordingDeliver:
    """Window records a callback; slack/ntfy call an optional send hook."""

    def __init__(
        self,
        *,
        send: SendFn | None = None,
        on_window: WindowFn | None = None,
    ) -> None:
        self.send = send
        self.on_window = on_window
        self.records: list[tuple[DeliverTo, str]] = []

    async def __call__(self, channel: DeliverTo, summary: str) -> None:
        self.records.append((channel, summary))
        if channel == "window":
            if self.on_window is not None:
                await self.on_window(summary)
            else:
                log.info(
                    "scheduled delivery to window",
                    extra={"extra_fields": {"summary_len": len(summary)}},
                )
            return
        if self.send is not None:
            await self.send(channel, summary)
            return
        log.info(
            "scheduled delivery skipped (no send hook)",
            extra={"extra_fields": {"channel": channel}},
        )


async def run_due_jobs(
    data_dir: Path,
    now: datetime,
    *,
    run_turn: TurnFn,
    deliver: Deliver,
    in_flight: InFlight | None = None,
    on_parked: ParkHook | None = None,
) -> list[str]:
    """Fire each due job once, deliver once, then advance. One works at a time.

    ``in_flight`` is the guard Run now claims too. A due id already in it
    is left due: the tick must not wait, or one manual turn would hold
    every other job (and shutdown) until it returned.

    A job may wait for a model server that is down. The next ones work
    meanwhile (line.py), and of the jobs of one call only the first waits
    for the same server (server_wait.py).
    """
    # One read of each calendar for this tick, even if the file changes
    # while the jobs run. The next tick looks at the mtime again.
    begin_tick()
    now_utc = as_utc(now)
    jobs = await asyncio.to_thread(list_jobs, data_dir)
    for job in jobs:
        if job.paused or job.next_run is not None or job.cadence is None:
            continue
        await write_off_loop(save_job, data_dir, arm_cadence_job(job, now_utc))
    jobs = await asyncio.to_thread(list_jobs, data_dir)
    guard = in_flight or InFlight()
    first = FirstToWait()

    async def fire(job: Job) -> str | None:
        async with JobTurn(guard.line, first) as turn:
            JOB_TURN.set(turn)  # this task's own
            if not guard.claim(job.id):
                return None
            try:
                # It stood in line since the list was read.
                fresh = await asyncio.to_thread(get_job, data_dir, job.id)
                if fresh is None or not due_jobs([fresh], now_utc):
                    return None
                await _run_one(
                    data_dir,
                    fresh,
                    now_utc,
                    run_turn,
                    deliver,
                    on_parked=on_parked,
                    in_flight=in_flight,
                    told=guard.told,
                )
            finally:
                guard.release(job.id)
            await guard.changed()
            return job.id

    fired = await asyncio.gather(
        *(fire(job) for job in due_jobs(jobs, now_utc)), return_exceptions=True
    )
    for end in fired:
        if isinstance(end, BaseException):
            raise end
    return [job_id for job_id in fired if isinstance(job_id, str)]


async def begin_manual_run(data_dir: Path, job_id: str, in_flight: InFlight) -> Job | str:
    """Claim ``job_id`` for Run now, or an error code the handler can send.

    The claim is synchronous and happens before the caller schedules the
    turn, so the ``job_list`` it replies with already shows the row running.
    """
    job = await asyncio.to_thread(get_job, data_dir, job_id)
    if job is None:
        return "job_not_found"
    if not in_flight.claim(job.id):
        return "job_running"
    return job


async def run_manual_job(
    data_dir: Path,
    job: Job,
    now: datetime,
    *,
    run_turn: TurnFn,
    deliver: Deliver,
    on_parked: ParkHook | None = None,
    in_flight: InFlight | None = None,
    joins: CutRun | None = None,
) -> None:
    """One explicit fire. Receipt and delivery, without touching the schedule.

    ``advance_job`` is what spends a one-shot and moves the 7:45 slot.
    Run now is not that: the receipt goes onto the row as it is after the
    turn, so a pause or an edit made while it ran stays, and a job deleted
    in that window is not written back into existence. A park is the same
    shape: the schedule stays, and the watch is armed only after the row
    is on disk. *joins* is such a fire that a restart cut (cut.py).
    """
    opened = marks_run(data_dir, job.id, now, trigger="manual")
    result = await _turn_result(job, run_turn, in_flight, opened=opened, joins=joins)
    if result.waiting and result.session_id:
        await _park_and_arm(
            data_dir,
            job,
            now,
            result,
            advance=False,
            trigger="manual",
            scheduled_for=None,
            deliver=deliver,
            on_parked=on_parked,
        )
        return
    if result.waiting:
        result = TurnResult(summary=result.summary or "a tool call", ok=False)
    stamped = await stamp_run(data_dir, job.id, now, result)
    remembered = await _remember_run(
        data_dir,
        job.id,
        now,
        result,
        trigger="manual",
        scheduled_for=None,
        deleted=stamped is None,
    )
    await deliver_job(
        deliver,
        data_dir,
        stamped,
        (stamped or job).deliver_to,
        result.summary,
        now,
        body=result.report,
        card=result.card,
        started_at=remembered.started_at,
    )
    if stamped is not None and result.starts_next:
        await _start_chain(
            data_dir,
            stamped,
            now,
            run_turn=run_turn,
            deliver=deliver,
            in_flight=in_flight,
            on_parked=on_parked,
        )


async def stamp_run(
    data_dir: Path,
    job_id: str,
    now: datetime,
    result: TurnResult,
    *,
    settle: Callable[[Job], ScheduledSettle] | None = None,
) -> Job | None:
    """Put what a run changed onto the job's row as it is now (TD-5533).

    The turn can take minutes, and the person can pause, edit or delete
    the job meanwhile. Saving the row read before the turn undid all of
    that. *settle* is the slot's own change. None when the job is gone.
    """
    over: dict[str, object] = {"running": None}

    def mutate(current: Job) -> Job:
        settled = None if settle is None else settle(current)
        return record_run(
            current.model_copy(
                update=over if settled is None else {**settled.updates, **over, "run_open": False}
            ),
            now,
            status="ok" if result.ok else "failed",
            summary=result.summary if settled is None else settled.receipt,
            session_id=result.session_id,
            outcome=result.outcome,
            card=result.card,
        )

    return await write_off_loop(transform_job, data_dir, job_id, mutate)


async def _run_one(
    data_dir: Path,
    job: Job,
    now: datetime,
    run_turn: TurnFn,
    deliver: Deliver,
    *,
    on_parked: ParkHook | None = None,
    in_flight: InFlight | None = None,
    told: set[tuple[str, str | None]],
) -> None:
    # A parked approval still owns the previous session. The next slot
    # is missed before grace, which would otherwise describe the same
    # instant as late and open nothing for a different reason.
    if await skip_if_parked(data_dir, job, now, deliver):
        return
    # Grace is the regular slot only. A retry is already that slot's
    # second chance; skipping it would drop the try the user asked for.
    # Run now never enters this function, so asking for a run cannot skip.
    # A slot a run already began is not late: ``take_slot`` closes it.
    if job.attempt == 0 and not began(job) and await skip_if_late(data_dir, job, now, deliver):
        return
    # The calendar is the regular slot only. A retry is that slot's later
    # try, and Run now never enters this function. A blocked day is not an
    # ok end, so the follow-on does not start. An unreadable file is not
    # a block: the turn still runs, and the receipt says so once.
    verdict = await consider_calendar(job)
    if job.attempt == 0 and verdict == "skip":
        await skip_for_calendar(data_dir, job, now)
        return
    if not await take_slot(data_dir, job, now, deliver, told):
        return
    await use_slot(
        data_dir,
        job,
        now,
        run_turn,
        deliver,
        on_parked=on_parked,
        in_flight=in_flight,
        calendar_unread=verdict == "unreadable",
    )


async def use_slot(
    data_dir: Path,
    job: Job,
    now: datetime,
    run_turn: TurnFn,
    deliver: Deliver,
    *,
    on_parked: ParkHook | None = None,
    in_flight: InFlight | None = None,
    calendar_unread: bool = False,
    joins: CutRun | None = None,
) -> None:
    """The run of the slot that *job* has taken, to its receipt. *joins*: a restart cut
    it, and its turn goes on (cut.py)."""
    opened = marks_run(data_dir, job.id, now, slot=job.next_run)
    try:
        result = await _turn_result(job, run_turn, in_flight, opened=opened, joins=joins)
    except asyncio.CancelledError:
        with contextlib.suppress(OSError):
            await give_back(data_dir, job)
        raise
    if calendar_unread:
        result = replace(result, summary=note_unreadable(result.summary))
    if result.waiting and result.session_id:
        # Not settle_scheduled: a waiting card is not a failure, so it
        # must not arm a retry, and the slot still advances once.
        await _park_and_arm(
            data_dir,
            job,
            now,
            result,
            advance=True,
            trigger="schedule",
            scheduled_for=job.next_run,
            deliver=deliver,
            on_parked=on_parked,
        )
        return
    if result.waiting:
        result = TurnResult(summary=result.summary or "a tool call", ok=False)
    # The instant that just came due. A retry's next_run is that instant,
    # not the morning slot it is standing in for.
    fired = job.next_run
    settled = ScheduledSettle({}, result.summary, True, None, None)

    def settle(current: Job) -> ScheduledSettle:
        # A new time or cadence set during the run is the person's: this run
        # neither moves it nor retries over it.
        nonlocal settled
        if same_schedule(current, job):
            settled = settle_scheduled(
                current,
                now,
                ok=result.ok,
                reason=failure_reason(
                    ok=result.ok, error_code=result.error_code, summary=result.summary
                ),
                summary=result.summary,
            )
        return settled

    # Stamp the next slot (and the run receipt) before notify. Deliver-first
    # left an overdue ``next_run`` on disk if the test (or a crash) observed
    # the record before ``save_job`` finished — a second tick would fire again.
    # An intermediate failure still stamps the receipt, and does not deliver:
    # the channel hears the slot once, when it succeeds or the tries run out.
    stamped = await stamp_run(data_dir, job.id, now, result, settle=settle)
    remembered = await _remember_run(
        data_dir,
        job.id,
        now,
        result,
        trigger="schedule",
        scheduled_for=fired,
        attempt=settled.attempt,
        attempts=settled.attempts,
        deleted=stamped is None,
    )
    # A deleted job is not tried again, so this end is the slot's last word.
    if stamped is not None and not settled.deliver:
        log.info(
            "scheduled run will retry",
            extra={"extra_fields": {"job_id": job.id, "attempt": settled.attempt}},
        )
        return
    await deliver_job(
        deliver,
        data_dir,
        stamped,
        (stamped or job).deliver_to,
        settled.receipt,
        now,
        body=result.report,
        card=result.card,
        started_at=remembered.started_at,
    )
    if stamped is not None and result.starts_next:
        await _start_chain(
            data_dir,
            stamped,
            now,
            run_turn=run_turn,
            deliver=deliver,
            in_flight=in_flight,
            on_parked=on_parked,
        )


async def _park_and_arm(
    data_dir: Path,
    job: Job,
    now: datetime,
    result: TurnResult,
    *,
    advance: bool,
    trigger: Literal["schedule", "manual"],
    scheduled_for: str | None,
    deliver: Deliver,
    on_parked: ParkHook | None,
) -> None:
    """Save the park, deliver the waiting line, then arm the watch."""
    session_id = result.session_id
    if session_id is None:
        return
    started = await park_run(
        data_dir,
        job,
        now,
        session_id=session_id,
        summary=result.summary,
        advance=advance,
        trigger=trigger,
        scheduled_for=scheduled_for,
        deliver=deliver,
    )
    if on_parked is not None:
        on_parked(job.id, session_id, started)


async def _start_chain(
    data_dir: Path,
    parent: Job,
    now: datetime,
    *,
    run_turn: TurnFn,
    deliver: Deliver,
    in_flight: InFlight | None,
    on_parked: ParkHook | None,
) -> None:
    """After an ok fire, start ``then`` if the job has one.

    Imported here so loading the runner does not load the chain, which
    imports this module for the turn.
    """
    from .chain import follow_chain

    await follow_chain(
        data_dir,
        parent,
        now,
        depth=0,
        run_turn=run_turn,
        deliver=deliver,
        in_flight=in_flight,
        on_parked=on_parked,
    )


async def _remember_run(
    data_dir: Path,
    job_id: str,
    now: datetime,
    result: TurnResult,
    *,
    trigger: Literal["schedule", "manual"],
    scheduled_for: str | None,
    attempt: int | None = None,
    attempts: int | None = None,
    deleted: bool = False,
) -> JobRun:
    """Append the fire off the event loop. ``last_*`` stays the row summary."""
    status: Literal["ok", "failed"] = "ok" if result.ok else "failed"
    return await write_off_loop(
        append_run,
        data_dir,
        job_id,
        started_at=now,
        scheduled_for=scheduled_for,
        trigger=trigger,
        status=status,
        outcome=result.outcome,
        card=result.card,
        summary=result.summary,
        session_id=result.session_id,
        attempt=attempt,
        attempts=attempts,
        deleted=deleted,
    )


async def _turn_result(
    job: Job,
    run_turn: TurnFn,
    in_flight: InFlight | None,
    *,
    opened: Callable[[str], Awaitable[None]] | None = None,
    joins: CutRun | None = None,
) -> TurnResult:
    if in_flight is not None:
        await in_flight.changed()
    # The callback stays (workspace, instruction). The pin is task-local so
    # the session opens on the job's model, and the next job on this task
    # does not inherit it. Widening TurnFn would break every test fake.
    token = bind_scheduled_pin(
        job, joins=None if joins is None else joins.session_id, opened=opened
    )
    try:
        try:
            outcome = await run_turn(Path(job.workspace), job.instruction)
        except TimeoutError as exc:
            # The wait for turn_complete, not a provider status. It is the
            # same kind of blip as a read timeout: try the slot again.
            log.exception(
                "scheduled turn timed out",
                extra={"extra_fields": {"job_id": job.id}},
            )
            return TurnResult(
                summary=f"scheduled run failed: {exc}",
                ok=False,
                error_code="timeout",
            )
        except Exception as exc:
            log.exception(
                "scheduled turn failed",
                extra={"extra_fields": {"job_id": job.id, "error": str(exc)}},
            )
            return TurnResult(summary=f"scheduled run failed: {exc}", ok=False)
        if isinstance(outcome, TurnResult):
            return outcome
        return TurnResult(summary=outcome)
    finally:
        reset_scheduled_pin(token)


async def _new_chat(host: SessionHost, workspace: Path, pin: ScheduledPin) -> str | TurnResult:
    """The chat a run begins in, or why it cannot begin.

    Every early return is a failure the user needs to see on the job row —
    a workspace that has been moved or deleted is the common one. A pinned
    preset that has left the catalog is the same kind of failure: a receipt,
    not a silent switch to the window's model.
    """
    blocked = await scheduled_run_block(host.config.presets, grok_binary=host.config.engine.binary)
    if blocked is not None:
        return TurnResult(blocked, ok=False, error_code=_pin_block_code(blocked))
    if not await asyncio.to_thread(workspace.is_dir):
        return TurnResult(
            f"workspace is not a directory: {workspace}",
            ok=False,
            error_code="workspace_missing",
        )
    raw = await host._start_session(
        str(workspace), preset=pin.preset, engine=pin.engine, permissions=pin.permissions
    )
    if raw is None:
        return TurnResult("open_workspace did not return a session", ok=False)
    opened = json.loads(raw)
    session_id = opened.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return TurnResult("open_workspace did not return a session", ok=False)
    return session_id


async def run_turn_on_daemon(
    host: SessionHost, workspace: Path, message: str, in_flight: InFlight | None = None
) -> TurnResult:
    """In-process ``tst run``: start a session, one user message, wait.

    A run that a restart cut goes on in the session it has (``pin.joins``).
    """
    pin = current_scheduled_pin()
    session_id = pin.joins or await _new_chat(host, workspace, pin)
    if isinstance(session_id, TurnResult):
        return session_id
    getter = getattr(host.session_registry, "get", None)
    if getter is None:
        return TurnResult("daemon has no session registry", ok=False, session_id=session_id)
    session = getter(session_id)
    if not isinstance(session, Session):
        return TurnResult(
            f"session {session_id} was not registered", ok=False, session_id=session_id
        )
    stop: asyncio.Task[None] | None = None
    if in_flight is not None and pin.job_id is not None and pin.job_id in in_flight:
        if in_flight.stopping(pin.job_id) and pin.joins is None:
            return TurnResult(
                STOPPED_SUMMARY, ok=False, session_id=session_id, error_code=STOPPED_ERROR_CODE
            )
        stop = asyncio.create_task(in_flight.carry_stop(pin.job_id, session))
    if pin.opened is not None and pin.joins is None:
        await pin.opened(session_id)
    # TD-5602: nobody watches this turn, so what it leaves running is
    # stopped with it (``ends_with_the_turn``). Cleared on return.
    session.scheduled_run = True
    session.reports_to = pin.deliver_to  # the alerts take it back at the turn's end
    # TD-5263: read by the daemon's skip-all hooks for this session.
    session.ignores_skip_all = pin.ignore_skip_all
    if (place := JOB_TURN.get()) is not None:
        session.job_turn, session.waits_for = place, place.first.rule(session_id)
    try:
        result = await _await_scheduled_turn(host, session_id, session, message)
    finally:
        session.scheduled_run = False
        session.job_turn = session.waits_for = None
        if stop is not None:
            stop.cancel()
    if not result.waiting and _finished_turn(session) is None:
        session.reports_to = None  # cut off before its end: the next turn is a person's
    # SECUX2-01: a run nobody watches never waits on the trust card; it ran
    # without the project's own files, and its receipt says so in one line.
    if folder_trust.withheld(session.workspace_path):
        first, rest = NOT_TRUSTED_NOTE, result.summary
        if job_ending(session)[1]:  # what it left stays the first line (TD-5521)
            needs, _, reply = result.summary.partition("\n")
            first, rest = needs, f"{NOT_TRUSTED_NOTE}\n{reply}".rstrip()
        result = replace(result, summary=f"{first}\n{rest}")
    return result


WAITED_FOR_SERVER = "The model server was not answering, and the run was waiting for it."


async def _await_scheduled_turn(
    host: SessionHost, session_id: str, session: Session, message: str
) -> TurnResult:
    """Send the job's message and wait for the turn, a park or the limit."""
    pin = current_scheduled_pin()
    used = 0.0
    if pin.joins is not None and _has_begun(session):
        # TD-5587: the time that TST Desk was off does not count.
        spent = session.turn_place.file.spent if session.turn_place is not None else {}
        used = float(spent.get("lasted", 0))
    else:
        # In the list like a chat somebody typed in, not one more "New chat" (TD-5582).
        await host.name_chat(session_id, message)
        sent = await asyncio.to_thread(sent_now, pin.timezone)
        queued = QueuedUserMessage(display=message, provider=message, sent=sent)
        await session.add_user_message(queued)
    # The job's own limit wins. Otherwise the config. An approval returns
    # before the budget; hitting it cancels the turn instead of leaving
    # the loop running after the waiter has given up.
    budget = run_limit_seconds(
        pin.max_run,
        float(host.config.scheduler.max_run_seconds),
    )
    try:
        parked = await await_turn_or_approval(session, max(budget - used, 0.0))
    except TimeoutError:
        wait = session.server_down
        server_code = wait.code if wait is not None else None
        await _stop_over_limit(host, session_id, session, stop_summary(budget))
        if server_code is not None:
            # The limit ran out on the model server, not on the work: the
            # job's own ``retries`` read the server's code (TD-5154).
            log.info(
                "scheduled run ended waiting for its model server",
                extra={"extra_fields": {"session_id": session_id, "code": server_code}},
            )
            return TurnResult(
                f"{stop_summary(budget)} {WAITED_FOR_SERVER}",
                ok=False,
                session_id=session_id,
                error_code=server_code,
            )
        log.info(
            "scheduled run stopped at max run time",
            extra={"extra_fields": {"session_id": session_id, "limit_seconds": budget}},
        )
        return TurnResult(
            stop_summary(budget),
            ok=False,
            session_id=session_id,
            error_code=MAX_RUN_ERROR_CODE,
        )
    if parked:
        return TurnResult(
            pending_tool_summary(session),
            ok=True,
            session_id=session_id,
            waiting=True,
        )
    summary, failed, code = turn_outcome(session)
    # A stopped run's half answer is in its chat. An email of it alone would
    # not say that it was stopped.
    stopped = code == STOPPED_ERROR_CODE
    text = final_assistant_text(session.event_log.all_events)
    report = None if stopped else _with_reason(session, text) or None
    ending = job_ending(session)
    return TurnResult(
        summary,
        ok=not failed,
        session_id=session_id,
        error_code=code,
        report=f"{ending.head}\n\n{report}" if ending.head and report else report,
        outcome=ending.outcome,
        card=ending.card,
        left_open=host.config.loop.enforcement == "enforce" and _left_open(session),
    )


def _has_begun(session: Session) -> bool:
    """Whether the run's message is in its chat."""
    return session.turn_in_flight or any(
        isinstance(event, UserTurn | TurnComplete) for event in session.event_log.all_events
    )


async def _stop_over_limit(
    host: SessionHost, session_id: str, session: Session, reason: str
) -> None:
    """Cancel the session the limit cut, including its loop task.

    ``session.cancel`` alone sets the flag. The runner task is what is
    still inside the provider call, so the registry cancel is the one
    that actually stops it. A host with no registry still flags the session.
    *reason* lands on the ``cancelled`` state, so the transcript names the
    limit rather than the user (TD-5018).
    """
    cancel = getattr(host.session_registry, "cancel", None)
    if cancel is not None:
        await cancel(session_id, reason=reason)
        return
    await session.cancel(reason)


def turn_summary(session: Session) -> str:
    """Assistant text from the turn, or the failed ``error_code``."""
    return turn_outcome(session)[0]


class JobEnding(NamedTuple):
    """How the job of a turn ended (TD-5521), each None when it failed or was no job."""

    outcome: TurnOutcome | None = None
    #: The title of its card (TD-5607), and what stands below it.
    card: CardState | None = None
    head: str | None = None
    #: It names something of the work itself, so it is a receipt also with no reply at all.
    left: bool = False


def job_ending(session: Session) -> JobEnding:
    """How the job of the turn just finished ended.

    Nobody watched it, so its receipt opens with the sentence of its card. The title stands
    beside the receipt in the window, and above it in a message (``deliver_job``).
    """
    event = _finished_turn(session)
    if event is None or event.card is None:
        return JobEnding(event.outcome if event is not None else None)
    left = any(need.kind in CHECKS for need in event.before)
    left = left or any(need.kind not in NAMED_ONLY for need in event.needs)
    return JobEnding(event.outcome, event.card.state, below_title(event) or None, left)


def _left_open(session: Session) -> bool:
    """Whether the turn just finished stopped with items of its list open."""
    event = _finished_turn(session)
    return event is not None and any(need.kind == "open" for need in event.needs)


def _finished_turn(session: Session) -> TurnComplete | None:
    """How the last turn ended, or None when it failed or none has."""
    ends = [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]
    return ends[-1] if ends and not ends[-1].failed else None


def _with_reason(session: Session, text: str) -> str:
    """*text*, then why the turn failed when a model call did (TD-5530).

    The reason is no part of the reply, and a receipt or a mail without it
    would only have the code.
    """
    ends = [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]
    if not ends or ends[-1].failure is None:
        return text
    return f"{text}\n\n{ends[-1].failure.detail}".strip()


def turn_outcome(session: Session) -> tuple[str, bool, str | None]:
    """``(summary, failed, error_code)`` for the turn just finished.

    A turn that ends with ``turn_complete.failed`` is a failure even though
    it produced a summary, and a turn that produced no text at all is one
    too — "it ran and said nothing" is not something to report as success.
    The code is separate from the summary so a retry can tell a down
    provider from a rejected key without reading the sentence. A turn the
    person stopped, or whose chat they ended, did not do its job either.
    """
    failed_code: str | None = None
    for event in reversed(session.event_log.all_events):
        if isinstance(event, TurnComplete) and event.error_code == STOPPED_ERROR_CODE:
            return STOPPED_SUMMARY, True, STOPPED_ERROR_CODE
        if isinstance(event, TurnComplete) and event.failed:
            failed_code = event.error_code or "turn_failed"
            break
    if failed_code is None and chat_ended(session):
        return STOPPED_SUMMARY, True, STOPPED_ERROR_CODE
    text = final_assistant_text(session.event_log.all_events)
    ending = job_ending(session)
    if failed_code is None and ending.head and (ending.left or text):
        return f"{ending.head}\n{text}".rstrip(), False, None
    text = _with_reason(session, text)
    if text:
        return text, failed_code is not None, failed_code
    if failed_code is not None:
        return failed_code, True, failed_code
    if "".join(shown_deltas(session.event_log.all_events)).strip():
        return NO_REPORT, False, None  # it said that the goal is met, and no more
    return "the scheduled turn produced no output", True, None


def _pin_block_code(summary: str) -> str:
    """Stable code for a pin that cannot start. The summary stays the receipt."""
    if summary == "grok engine is unavailable":
        return "engine_unavailable"
    if summary.endswith("it runs only on the grok engine"):
        return "engine_mismatch"
    return "preset_missing"
