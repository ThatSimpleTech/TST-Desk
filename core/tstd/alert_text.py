"""What an alert channel says about one event (TD-5507).

Slack, ntfy, Discord, Telegram and email all send this text, so a new
reason to alert is added once and reaches every channel. ALWAYSON-11 was
four copies of this mapping, none of which knew that a chat can pause.
"""

from __future__ import annotations

from .call_words import call_words
from .plan_review import plan_review_text
from .protocol import (
    ApprovalRequest,
    DaemonEvent,
    PlanReview,
    ProviderRetry,
    QuestionRequest,
    TodoLoop,
    TurnComplete,
)
from .protocol import SessionState as SessionStateEvent
from .questions import question_text
from .turn_card import FIRST_VERSION, card_line_of, first_version

GOES_ON = "The work goes on by itself when it answers."
_PAUSED_FALLBACK = "The chat is waiting for you"
#: How the reason began when an older version paused a turn that repeated itself.
_GUARD = "progress guard:"


#: The end of a turn that was no job, so that no card says it.
ANSWERED_TITLE = "Turn complete"
ANSWERED = "The agent finished a turn"


def message_for(event: DaemonEvent) -> str | None:
    """Alert text for *event*, or ``None`` when it alerts nobody.

    ``paused`` is only ever entered by ``Session.pause_at_cap``: a
    cap, a second crash in the same step. A person has to lift it. Stop
    never enters it, and the turn it ends (``stopped``) is no news to the
    person who clicked it.
    """
    if isinstance(event, TurnComplete):
        if event.error_code == "stopped":
            return None
        if event.failed:
            detail = event.error_code or "The turn did not finish"
            return f"Turn failed: {detail}"
        if event.card is not None and event.card.wakes:
            return None  # a command goes on from here, and the turn that it wakes tells (TD-5602)
        # A job says how it ended in the words of its card (TD-5607), and no more: what
        # never ran (TD-5579) stands in the Plan pane.
        return card_line_of(event) or f"{ANSWERED_TITLE}: {ANSWERED}"
    if isinstance(event, TodoLoop):
        # Once a job: the event itself comes with a file no second time (TD-5601).
        ready = first_version(event)
        return f"{FIRST_VERSION}: {ready}" if ready else None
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
        # That the work did not get on is a guess, and no news to anybody outside. No turn
        # pauses for it any more (TD-5593); that TST Desk crashed twice is a fact.
        guess = event.reason is not None and event.reason.startswith(_GUARD)
        return f"Paused: {_PAUSED_FALLBACK if guess else event.reason or _PAUSED_FALLBACK}"
    if isinstance(event, ApprovalRequest):
        body = call_words(event.summary) or f"The agent wants to run {event.tool_name}"
        return f"Approval needed: {body}"
    if isinstance(event, QuestionRequest):
        return f"Question: {question_text(event)}"
    if isinstance(event, PlanReview):
        return f"Plan ready for review: {plan_review_text(event)}"
    return None
