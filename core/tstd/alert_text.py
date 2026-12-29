"""What an alert channel says about one event (TD-5507).

Slack, ntfy, Discord, Telegram and email all send this text, so a new
reason to alert is added once and reaches every channel. ALWAYSON-11 was
four copies of this mapping, none of which knew that a chat can pause.
"""

from __future__ import annotations

from .plan_review import plan_review_text
from .protocol import (
    ApprovalRequest,
    DaemonEvent,
    PlanReview,
    ProviderRetry,
    QuestionRequest,
    TurnComplete,
)
from .protocol import SessionState as SessionStateEvent
from .questions import question_text
from .turn_outcome import ending_of

GOES_ON = "The work goes on by itself when it answers."
_PAUSED_FALLBACK = "The chat is waiting for you"


def message_for(event: DaemonEvent) -> str | None:
    """Alert text for *event*, or ``None`` when it alerts nobody.

    ``paused`` is only ever entered by ``Session.pause_at_cap``: a spend
    cap, the progress guard. A person has to lift it. Stop
    never enters it, and the turn it ends (``stopped``) is no news to the
    person who clicked it.
    """
    if isinstance(event, TurnComplete):
        if event.error_code == "stopped":
            return None
        if event.failed:
            detail = event.error_code or "The turn did not finish"
            return f"Turn failed: {detail}"
        # TD-5521: a job says how it ended, and what it leaves for the person;
        # any turn says what never ran (TD-5579), in the words of the chat.
        ending = ending_of(event)
        return ending or "Turn complete: The agent finished a turn"
    if isinstance(event, ProviderRetry):
        # Once per outage: the turn goes on by itself, so nobody has to act.
        if event.waiting is None or event.waiting.tries != 1:
            return None
        return f"Waiting for the model server: {event.waiting.failure} {GOES_ON}"
    return waiting_text(event)


def waiting_text(event: DaemonEvent) -> str | None:
    """The part of :func:`message_for` where the chat waits on a person."""
    if isinstance(event, SessionStateEvent):
        if event.state != "paused":
            return None
        # That the work did not get on is a guess, and no news to anybody outside.
        why = None if event.stuck else event.reason
        return f"Paused: {why or _PAUSED_FALLBACK}"
    if isinstance(event, ApprovalRequest):
        body = event.summary or f"The agent wants to run {event.tool_name}"
        return f"Approval needed: {body}"
    if isinstance(event, QuestionRequest):
        return f"Question: {question_text(event)}"
    if isinstance(event, PlanReview):
        return f"Plan ready for review: {plan_review_text(event)}"
    return None
