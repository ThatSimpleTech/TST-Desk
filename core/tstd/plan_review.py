"""The plan that ends read-only plan mode (TD-5123).

``exit_plan_mode`` parks its turn on the plan the way ``ask_user`` parks
on a question (TD-5121): the session goes to ``awaiting_approval``, the
``plan_review`` event puts the plan on every attached window and phone,
and the call waits on a session-owned future (no viewer owns it, prime
directive §2.5) until ``review_plan``, Stop, cancel or the approval
timeout. ``plan_reviewed`` then logs how it ended.

Approving ends plan mode and pins the plan: the session keeps it, the
``plan_pinned`` event shows it in the Plan pane, and every compaction
carries it into its summary. Rejecting keeps plan mode on and hands the
person's feedback to the model. Nothing here decides for the person:
skip-all releases approvals, never a plan.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .clip_text import keep_start
from .in_time import in_time
from .protocol import (
    DaemonEvent,
    GoalAnswer,
    GoalCheck,
    PlanOutcomeKind,
    PlanPinned,
    PlanReview,
    PlanReviewed,
    ReviewPlan,
    TierState,
    TodoLoop,
    build_error,
)
from .strands import Strand, here
from .task_list import carry_text as task_carry_text

if TYPE_CHECKING:
    from .session import Session

WAITING_REASON = "waiting for your plan review"


@dataclass(frozen=True)
class PlanReply:
    """How a parked plan review was resolved."""

    outcome: PlanOutcomeKind
    plan: str = ""
    edited: bool = False
    feedback: str = ""


@dataclass
class PendingPlan:
    """One ``exit_plan_mode`` call waiting for the person."""

    future: asyncio.Future[PlanReply]
    plan: str
    strand: Strand | None = field(default_factory=here)


def reviewed_before(session: Session, tool_call_id: str) -> PlanReply | None:
    """The person's review of this plan, when a restart came before the agent read it."""
    said = session.said_before(PlanReviewed, tool_call_id)
    if said is None or said.outcome not in ("approved", "rejected"):
        return None
    return PlanReply(said.outcome, said.plan, said.edited, said.feedback)


async def review(session: Session, tool_call_id: str, plan: str) -> PlanReply:
    """Park *plan* on *session* and wait for the person's review.

    Logs ``plan_review``, then ``plan_reviewed`` however it ends. On
    approval, plan mode is off and the plan pinned before that event, so
    a window that hears of it already has the new ``tier_state``.
    """
    fut: asyncio.Future[PlanReply] = asyncio.get_running_loop().create_future()
    # Stop or cancel may land before the review parks; it ends at once.
    if session.cancel_requested:
        fut.set_result(PlanReply("cancelled"))
    elif session.stop_turn_requested:
        fut.set_result(PlanReply("stopped"))
    session.pending_plans[tool_call_id] = PendingPlan(fut, plan)
    try:
        await session.note_card(tool_call_id)
        await session.event_log.add(
            PlanReview(session_id=session.id, tool_call_id=tool_call_id, plan=plan, seq=1)
        )
        await session.enter_awaiting(WAITING_REASON)
        reply = await _wait(fut, session.policy.approval_timeout_seconds)
    finally:
        session.pending_plans.pop(tool_call_id, None)
        await session.leave_awaiting("plan reviewed")
    if reply.outcome == "approved":
        await end_plan_mode(session)
        await pin_plan(session, reply.plan)
    if reply.outcome == "cancelled" and session.leaves_turn_open:
        return reply  # nobody answered: it is asked again when TST Desk is back
    await session.event_log.add(
        PlanReviewed(
            session_id=session.id,
            tool_call_id=tool_call_id,
            outcome=reply.outcome,
            plan=reply.plan,
            edited=reply.edited,
            feedback=reply.feedback,
            seq=1,
        )
    )
    return reply


async def _wait(fut: asyncio.Future[PlanReply], limit: float | None) -> PlanReply:
    if limit is None:
        return await fut
    try:
        # Shielded so expiry leaves the future alone: a late review then
        # finds it gone from the map and is refused, never half-applied.
        return await in_time(asyncio.shield(fut), limit)
    except TimeoutError:
        return PlanReply("timed_out")


def plan_review_text(event: PlanReview) -> str:
    """One line for a notification: the plan's first line, markup trimmed."""
    first = next((line.strip() for line in event.plan.splitlines() if line.strip()), "")
    first = first.lstrip("#*- ").strip()
    return keep_start(first, 120, "...")


def resolve_all(session: Session, outcome: PlanOutcomeKind) -> None:
    """End every parked plan review with *outcome* (Stop, cancel)."""
    for pending in session.pending_plans.values():
        if not pending.future.done():
            pending.future.set_result(PlanReply(outcome))


def answer(session: Session, msg: ReviewPlan) -> str | None:
    """Apply the person's ``review_plan``. An error frame, or ``None``."""
    pending = session.pending_plans.get(msg.tool_call_id)
    if pending is None or pending.future.done():
        return build_error(
            "no_pending_plan",
            f"No plan {msg.tool_call_id!r} is waiting in session {msg.session_id!r}",
            session_id=msg.session_id,
            in_reply_to=msg.type,
        )
    feedback = msg.feedback.strip()
    if msg.decision == "reject":
        pending.future.set_result(PlanReply("rejected", feedback=feedback))
        return None
    edited = msg.plan is not None and msg.plan.strip() != pending.plan.strip()
    plan = msg.plan.strip() if msg.plan is not None and edited else pending.plan
    if not plan:
        return build_error(
            "bad_plan",
            "An approved plan can't be empty. Edit it back in, or reject it.",
            session_id=msg.session_id,
            in_reply_to=msg.type,
        )
    pending.future.set_result(PlanReply("approved", plan=plan, edited=edited, feedback=feedback))
    return None


async def end_plan_mode(session: Session) -> None:
    """Turn plan mode off and tell every window (``tier_state``)."""
    # Imported here: local_worker imports session, which imports this module.
    from .local_worker import tier_state_event

    router = session.router
    if router is None:
        return
    router.set_plan(False)
    if session.config is not None:
        await session.event_log.add(tier_state_event(session, session.config))


async def pin_plan(session: Session, plan: str) -> None:
    """Make *plan* the session's pinned plan, open until it is carried out, and log it."""
    session.pinned_plan = plan
    session.plan_open = True
    if session.todo_loop is not None:
        session.todo_loop.owns_plan = True
    await _log_plan(session)


async def close_plan(session: Session) -> None:
    """The pinned plan is carried out: nothing holds a later turn to it."""
    session.plan_open = False
    await _log_plan(session)


async def _log_plan(session: Session) -> None:
    await session.event_log.add(
        PlanPinned(session_id=session.id, plan=session.pinned_plan, open=session.plan_open, seq=1)
    )


def restore_pinned_plan(session: Session, events: Sequence[DaemonEvent]) -> None:
    """On revive, the pinned plan is the newest ``plan_pinned`` event's, with what else the
    chat knows of older work."""
    for event in events:
        if isinstance(event, PlanPinned):
            session.pinned_plan = event.plan
            session.plan_open = event.open is True
    restore_older_work(session, events)


def restore_older_work(session: Session, events: Sequence[DaemonEvent]) -> None:
    """What the chat's branch knows of older work: what its jobs left without a clear end,
    and what the agent was last asked about."""
    # Imported here: it reads the chat's rows, which cycles back to the session.
    from .branch_log import branch_events

    session.left_unclear = session.asked_about = None
    for event in branch_events(events):
        if isinstance(event, GoalCheck) and event.scope == "goal":
            session.left_unclear = event.left
        elif isinstance(event, TodoLoop) and event.kind == "older_asked":
            session.asked_about = event.about


def left_after(answer: GoalAnswer, reason: str | None, left: str | None) -> str | None:
    """What a goal's *answer* leaves missing of its own job, where *left* was missing."""
    if answer == "closer":
        return None
    if answer in ("not_sure", "unanswered"):
        return reason or left or ""
    return left


def both_left(before: str | None, now: str | None) -> str | None:
    """What two jobs left missing, each thing once."""
    if not before or not now or now in before.split("; "):
        return before or now
    return f"{before}; {now}"


def restored_plan_mode(saved: bool | None, events: Sequence[DaemonEvent]) -> bool:
    """Whether a revived session is still planning.

    Plan mode is read-only, so a restart must not quietly end it: only
    approving a plan or turning it off does. *saved* is the session row's
    ``plan_mode``. A row written before that field (None) falls back to
    the newest ``tier_state`` in the log, which every plan change logs.
    """
    if saved is not None:
        return saved
    newest = next((e for e in reversed(events) if isinstance(e, TierState)), None)
    return newest is not None and newest.plan


async def keep_pinned_plan_visible(session: Session) -> None:
    """Log the pinned plan again when the log window no longer has it.

    The newest ``plan_pinned`` event is the plan's only copy on disk, as
    the newest ``task_list`` is the list's (TD-5122): a restart reads it
    back and the next compaction carries it, so a rotation that drops it
    puts it back.
    """
    if not session.pinned_plan:
        return
    if any(isinstance(e, PlanPinned) for e in session.event_log.all_events):
        return
    await _log_plan(session)


def plan_carry_text(session: Session) -> str:
    """What a compaction carries for the pinned plan; empty when there is none.

    A summary may keep the model's own words from while it was planning, and
    not the approval that ended it, so an open plan says that plan mode is off.
    """
    plan = session.pinned_plan.strip()
    if not plan:
        return ""
    router = session.router
    approved = session.plan_open and not (router is not None and router.plan_mode)
    return (
        f"{'Plan mode is off. ' if approved else ''}"
        "The plan the user approved, after the message that asked for it (pinned). What that "
        "message still needs is this plan carried out, unless the plan is finished or the user "
        f"has changed it:\n{plan}"
    )


def carry_for(session: Session, events: Sequence[DaemonEvent] | None = None) -> str:
    """Everything a compaction carries for *session*: the pinned plan, the task list, then
    the commands that still fail (TD-5597). It reads the log for those, so ask for it when
    there is something to fold. *events* are the log's, with what is about to be added."""
    from .failed_commands import failed_commands_text  # its imports lead back here

    parts = (
        plan_carry_text(session),
        task_carry_text(session.task_list, session.work_goal),
        failed_commands_text(session, events),
    )
    return "\n\n".join(p for p in parts if p)


def format_reply(reply: PlanReply, *, still_planning: bool) -> str:
    """The tool result text the model reads for an approved or rejected plan.

    *still_planning* is whether plan mode is on as the call returns: the
    person may have turned it off from the composer while the plan waited.
    """
    said = f"\n\nThe user said: {reply.feedback}" if reply.feedback else ""
    if reply.outcome == "rejected":
        if not still_planning:
            return (
                "The user rejected the plan, so don't carry it out. Plan mode is off now; "
                "go on as the user asks." + said
            )
        return (
            "The user rejected the plan. Plan mode is still on: nothing may change yet. "
            "Revise the plan (research more if you need to) and call exit_plan_mode again." + said
        )
    how = "edited and approved" if reply.edited else "approved"
    return (
        f"The user {how} the plan. Plan mode is off: carry it out now. It is pinned, so it "
        f"stays with you through compaction.{said}\n\nThe approved plan:\n{reply.plan}"
    )


UNREVIEWED: dict[PlanOutcomeKind, tuple[str, str]] = {
    "stopped": ("plan_review_stopped", "The user stopped the turn before reviewing the plan."),
    "cancelled": ("plan_review_cancelled", "The session ended before the user reviewed the plan."),
    "timed_out": (
        "plan_review_timed_out",
        "No review came before the approval timeout. Plan mode is still on; end your turn "
        "with the plan in your reply so the user can review it later.",
    ),
}
