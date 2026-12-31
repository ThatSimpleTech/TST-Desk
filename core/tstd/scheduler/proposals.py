"""A scheduled job the agent proposes and only the person saves (TD-5263).

``schedule_propose`` writes nothing. It parks a draft on the session and
puts a card in the chat; the job exists only once the person presses Save,
which sends the ordinary ``save_job`` from their window. A tool cannot
send that message, so no approval setting can make the agent schedule
itself: skip-all acts on approvals, and there is no approval here to skip.

The draft is narrow on purpose. The model gives the instruction and when;
the workspace is the calling session's project, and the model, the
engine, where the result is delivered and every other field are the
person's to set.

A change to a job of this project, or its pause, goes the same way (TD-5602):
the card shows the job as it is and as it would be, and only Save changes it.
"""

from __future__ import annotations

import secrets
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..protocol import JobAsItIs, ScheduleProposal, ScheduleProposalDecision
from .edit import apply_job_edit, back_to_asking
from .models import (
    Job,
    JobValidationError,
    local_next_run,
    normalize_cadence,
    normalize_next_run,
    normalize_timezone,
    reject_secrets,
)
from .schedule import next_run_after

if TYPE_CHECKING:
    from ..session import Session

MAX_OPEN = 3
MIN_INTERVAL = timedelta(minutes=1)
INSTRUCTION_CAP = 4000
_TIME = "%Y-%m-%dT%H:%M:%SZ"


class ScheduleRefusal(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class JobChange:
    """What the agent wants to be different about a job; None keeps what the job has."""

    #: The job when it was proposed, as the card shows it.
    job: Job
    instruction: str | None = None
    #: Empty for a job that no longer repeats.
    cadence: str | None = None
    next_run: str | None = None
    timezone: str | None = None
    #: The job is paused, and nothing else changes.
    stop: bool = False

    def saved_as(self, instruction: str | None, cadence: str | None) -> JobChange:
        """The change with what the person edited on the card before Save.

        What they left as the card showed it is not theirs: a job that was edited in the
        Scheduled pane since then keeps what this change does not name.
        """
        shown = self.on(self.job)
        text, rule = (instruction or "").strip(), (cadence or "").strip()
        if self.stop:
            return self
        return replace(
            self,
            instruction=text if text not in ("", shown.instruction) else self.instruction,
            cadence=rule if rule not in ("", shown.cadence) else self.cadence,
        )

    def on(self, job: Job) -> Job:
        """*job* with the change. Raises ``JobValidationError``; writes nothing."""
        # The engine paused a one-off that is over; nobody else did. With a new time it is
        # live again, as when the person gives it one in the Scheduled pane.
        over = job.cadence is None and job.next_run is None and job.last_run is not None
        revived = over and bool(self.cadence or self.next_run)
        changed = apply_job_edit(
            job,
            workspace=None,
            instruction=self.instruction,
            cadence=self.cadence,
            next_run=self.next_run,
            deliver_to=None,
            paused=self.stop or (job.paused and not revived),
            timezone=self.timezone,
            known_workspaces=(),
            preset=None,
            engine=None,
            known_presets={},
            grace=None,
            retries=None,
            retry_delay=None,
        )
        if changed.instruction != job.instruction:
            # The person let the work they knew go on unasked, and this is other work:
            # clear both "Work freely" and an agent-proposed job's allow_skip_all tick (W3A-10).
            changed = back_to_asking(job, changed)
        return changed


@dataclass(frozen=True)
class ParkedSchedule:
    """One open proposal. Held in memory on its session; gone after a restart."""

    proposal_id: str
    tool_call_id: str
    workspace: str
    instruction: str
    cadence: str | None
    next_run: str | None
    timezone: str | None
    #: Set when it changes a job there is; the fields above are then as they would be.
    change: JobChange | None = None


def _refuse_unattended(session: Session) -> None:
    # Imported here: tools -> scheduler would cycle at import time.
    from ..tools.ask_user import denies_every_ask

    if session.delegate_depth > 0:
        raise ScheduleRefusal(
            "schedule_unavailable", "A delegated task cannot propose a scheduled job."
        )
    if session.autonomy or session.scheduled_run or denies_every_ask(session):
        raise ScheduleRefusal(
            "schedule_unavailable",
            "An unattended run cannot propose a scheduled job: nobody is there to save it.",
        )


def _may_propose(session: Session) -> None:
    _refuse_unattended(session)
    if len(session.schedule_proposals) >= MAX_OPEN:
        raise ScheduleRefusal(
            "schedule_limit",
            f"{MAX_OPEN} proposals are already waiting for the user in this chat. "
            "Let them answer those first.",
        )


def _too_often(cadence: str, tz: str | None, now: datetime) -> bool:
    """Whether *cadence* ever fires twice within ``MIN_INTERVAL``."""
    when = now
    for _ in range(8):
        following = next_run_after(cadence, when, tz)
        if when is not now and following - when < MIN_INTERVAL:
            return True
        when = following
    return False


def draft_from(
    session: Session,
    *,
    instruction: str,
    cadence: str | None,
    run_at: str | None,
    timezone: str | None,
    tool_call_id: str,
    now: datetime | None = None,
) -> ParkedSchedule:
    """Check the ask and build the proposal. Raises ScheduleRefusal; writes nothing."""
    _may_propose(session)
    text = instruction.strip()
    if not text or len(text) > INSTRUCTION_CAP:
        raise ScheduleRefusal(
            "bad_request", f"The instruction must be 1 to {INSTRUCTION_CAP} characters."
        )
    has_cadence = bool(cadence and cadence.strip())
    has_run_at = bool(run_at and run_at.strip())
    if has_cadence == has_run_at:
        raise ScheduleRefusal("bad_request", "Give cadence or run_at, one of them.")
    moment = now or datetime.now(UTC)
    try:
        reject_secrets(text, "instruction")
        zone = normalize_timezone(timezone) or session.person_zone
        rule = normalize_cadence(cadence or "") if has_cadence else None
        once = normalize_next_run(local_next_run(run_at, zone) or "") if has_run_at else None
        if rule is not None:
            _refuse_too_often(rule, zone, moment)
    except JobValidationError as exc:
        raise ScheduleRefusal("bad_request", str(exc)) from None
    return ParkedSchedule(
        proposal_id=_new_id(),
        tool_call_id=tool_call_id,
        # The project, not a worktree copy of it, and never the model's choice.
        workspace=session.project_path,
        instruction=text,
        cadence=rule,
        next_run=once,
        timezone=zone,
    )


def _new_id() -> str:
    return f"sp_{secrets.token_hex(6)}"


def _refuse_too_often(rule: str, zone: str | None, now: datetime) -> None:
    if _too_often(rule, zone, now):
        raise ScheduleRefusal(
            "schedule_too_often",
            "A proposed job may run at most every 15 minutes. The user can shorten it "
            "by hand afterwards.",
        )


def change_from(
    session: Session,
    job: Job,
    *,
    instruction: str | None,
    cadence: str | None,
    run_at: str | None,
    timezone: str | None,
    stop: bool,
    tool_call_id: str,
    now: datetime | None = None,
) -> ParkedSchedule:
    """The same for a change to *job*, or its pause (TD-5602)."""
    _may_propose(session)
    text, rule, once = ((given or "").strip() for given in (instruction, cadence, run_at))
    if stop and (text or rule or once or timezone):
        raise ScheduleRefusal("bad_request", "Give stop with job_id alone.")
    if stop and job.paused:
        raise ScheduleRefusal("bad_request", "That job is paused already.")
    if rule and once:
        raise ScheduleRefusal("bad_request", "Give cadence or run_at, one of them.")
    if len(text) > INSTRUCTION_CAP:
        raise ScheduleRefusal(
            "bad_request", f"The instruction must be 1 to {INSTRUCTION_CAP} characters."
        )
    try:
        reject_secrets(text, "instruction")
        zone = normalize_timezone(timezone) or job.timezone or session.person_zone
        if rule:
            rule = normalize_cadence(rule) or ""
            _refuse_too_often(rule, zone, now or datetime.now(UTC))
        when = normalize_next_run(local_next_run(once, zone) or "") if once else None
        change = JobChange(
            job,
            instruction=text or None,
            cadence=rule or ("" if once else None),
            next_run=when,
            timezone=zone if rule or once or timezone else None,
            stop=stop,
        )
        after = change.on(job)
    except JobValidationError as exc:
        raise ScheduleRefusal("bad_request", str(exc)) from None
    if after == job:
        raise ScheduleRefusal("bad_request", "That job is like this already. Say what changes.")
    return ParkedSchedule(
        proposal_id=_new_id(),
        tool_call_id=tool_call_id,
        workspace=job.workspace,
        instruction=after.instruction,
        cadence=after.cadence,
        next_run=after.next_run,
        timezone=after.timezone,
        change=change,
    )


def next_runs(parked: ParkedSchedule, now: datetime, count: int = 3) -> list[str]:
    """When the job would next run, for the card."""
    if parked.change is not None and parked.change.on(parked.change.job).paused:
        return []
    if parked.cadence is None:
        return [parked.next_run] if parked.next_run else []
    out: list[str] = []
    when = now
    for _ in range(count):
        when = next_run_after(parked.cadence, when, parked.timezone)
        out.append(when.astimezone(UTC).strftime(_TIME))
    return out


def _about_change(change: JobChange | None) -> dict[str, Any]:
    """What the card says beside that of a change to a job there is."""
    if change is None:
        return {}
    job, after = change.job, change.on(change.job)
    was = JobAsItIs(
        instruction=job.instruction,
        cadence=job.cadence,
        next_run=job.next_run,
        timezone=job.timezone,
    )
    said = {
        "job_id": job.id,
        "stop": change.stop,
        "paused": after.paused,
        "asks_again": (
            after.permissions != job.permissions
            or (job.origin == "agent" and job.allow_skip_all and not after.allow_skip_all)
        ),
        "was": was,
    }
    # A window from before TD-5602 shows no card without an instruction. For a pause it
    # would show one for a new job.
    return {**said, "instruction": ""} if change.stop else said


async def propose(session: Session, parked: ParkedSchedule) -> None:
    """Park *parked* and put its card in the session's log."""
    session.schedule_proposals[parked.proposal_id] = parked
    await session.event_log.add(
        ScheduleProposal(
            session_id=session.id,
            seq=1,
            proposal_id=parked.proposal_id,
            tool_call_id=parked.tool_call_id,
            workspace=parked.workspace,
            instruction=parked.instruction,
            cadence=parked.cadence,
            next_run=parked.next_run,
            timezone=parked.timezone,
            next_runs=next_runs(parked, datetime.now(UTC)),
        ).model_copy(update=_about_change(parked.change))
    )


async def settle(
    session: Session, proposal_id: str, decision: str, job_id: str | None = None
) -> ParkedSchedule | None:
    """Close an open proposal and log how. None when it is not open."""
    parked = session.schedule_proposals.pop(proposal_id, None)
    if parked is None:
        return None
    await session.event_log.add(
        ScheduleProposalDecision(
            session_id=session.id,
            seq=1,
            proposal_id=proposal_id,
            decision=decision,  # type: ignore[arg-type]
            job_id=job_id,
        )
    )
    return parked


async def expire_restored(session: Session, events: Sequence[object]) -> int:
    """Log ``expired`` for every proposal a restart dropped. Returns how many.

    Proposals live in memory. Left open in the log, the replay would bring
    their cards back with Save live and every press would find nothing.
    """
    closed = {e.proposal_id for e in events if isinstance(e, ScheduleProposalDecision)}
    dropped = [
        e.proposal_id
        for e in events
        if isinstance(e, ScheduleProposal)
        and e.proposal_id not in closed
        and e.proposal_id not in session.schedule_proposals
    ]
    for proposal_id in dropped:
        await session.event_log.add(
            ScheduleProposalDecision(
                session_id=session.id, seq=1, proposal_id=proposal_id, decision="expired"
            )
        )
    return len(dropped)
