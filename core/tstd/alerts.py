"""What an alert says about one event, and which buttons may stand on it (TD-5599).

``alert_for`` is the one place that turns an event into an alert: its kind, a
title, one sentence and the buttons. ``phone_alerts.py`` keeps them for the
paired phones and sends them.

The rule for Approve is the window's own (``ui/src/lib/os-notify.ts``): only
where the line shows all that the call does. Both are tested with the cases in
``tests/fixtures/alert_buttons.json``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from .alert_text import ANSWERED, ANSWERED_TITLE, GOES_ON
from .autonomy.runner import DOD_MET
from .call_words import WHOLE_CHARS, call_words, length, with_arguments
from .clip_text import keep_start
from .logging import REDACTED
from .named_secrets import without_named_secrets
from .plan_review import plan_review_text
from .protocol import (
    AlertKind,
    ApprovalRequest,
    AutonomySummary,
    DaemonEvent,
    PlanReview,
    ProviderRetry,
    QuestionRequest,
    TodoLoop,
    TurnComplete,
)
from .protocol import SessionState as SessionStateEvent
from .questions import question_text
from .reveal import has_hidden
from .turn_card import FIRST_VERSION, below_title, first_version, title_of

# A longer question is read in the chat; the window's banner cuts it here too.
_BANNER_CHARS = 200

_COMMAND = re.compile(r"Run `(.*)`", re.DOTALL)
_FIRST_WORD = re.compile(r"^\w+ ", re.ASCII)
#: How the reason begins of a call on a site where the person is signed in
#: (``browser.sites.site_reason``).
_ON_A_SITE = "The model wants to act on "


@dataclass(frozen=True)
class AlertText:
    """One alert before it has an id: what happened, in a title and one sentence."""

    kind: AlertKind
    title: str
    text: str = ""
    #: The parked call it waits for. None: it waits for no answer.
    tool_call_id: str | None = None
    can_approve: bool = False
    can_deny: bool = False


def alert_for(event: DaemonEvent) -> AlertText | None:
    """The alert for *event*, or ``None`` when it is no news to somebody who is away."""
    if isinstance(event, ApprovalRequest):
        return _approval(event)
    if isinstance(event, QuestionRequest):
        text = _banner(question_text(event)) or "The agent is waiting for your answer"
        return AlertText("needs_you", "Question from the agent", text, event.tool_call_id)
    if isinstance(event, PlanReview):
        text = _banner(plan_review_text(event)) or "The agent is waiting for you to review its plan"
        return AlertText("needs_you", "Plan ready for review", text, event.tool_call_id)
    if isinstance(event, SessionStateEvent) and event.state == "paused":
        # Not why: the reason can be a guess about how the work gets on, and
        # no alert carries one.
        return AlertText("needs_you", "Paused", "The chat is waiting for you")
    if isinstance(event, ProviderRetry) and event.waiting is not None and event.waiting.tries == 1:
        # Once per outage: the turn goes on by itself, so nobody has to act.
        return AlertText("failed", "Waiting for the model server", GOES_ON)
    if isinstance(event, TodoLoop):
        ready = first_version(event)
        return (
            AlertText("first_version", FIRST_VERSION, without_named_secrets(ready))
            if ready
            else None
        )
    if isinstance(event, TurnComplete | AutonomySummary):
        kind = _ending_kind(event)
        if kind is not None:
            title, text = ending_card(event)
            return AlertText(kind, title, without_named_secrets(text))
    return None


def ending_card(event: TurnComplete | AutonomySummary) -> tuple[str, str]:
    """The title and the one sentence of an ending, for every place that tells it: those of
    the card at the end of the turn (TD-5607)."""
    if isinstance(event, AutonomySummary):
        # Not why it stopped, for the reason a pause does not say it.
        met = event.reason == DOD_MET
        return ("Unattended run complete" if met else "Unattended run stopped"), ""
    if event.failed:
        return "Turn failed", ""
    title = title_of(event.model_dump())
    return (title, below_title(event)) if title else (ANSWERED_TITLE, ANSWERED)


def _ending_kind(event: TurnComplete | AutonomySummary) -> AlertKind | None:
    if isinstance(event, AutonomySummary):
        return "ended" if event.reason == DOD_MET else "needs_you"
    if event.error_code == "stopped":
        return None  # no news to the person who pressed Stop
    if event.failed:
        return "failed"
    if event.card is not None and event.card.wakes:
        return None  # a command goes on from here, and the turn that it wakes rings (TD-5602)
    return "needs_you" if event.card is not None and event.card.state == "needs_you" else "ended"


def goes_on_unattended(event: DaemonEvent, *, charter: bool) -> bool:
    """Whether *event* is only progress of an unattended run, which goes on by itself.

    Each round ends a turn and may start a review, so a run of forty rounds would ring
    repeatedly. The run tells its own end. A round that failed is news.
    """
    return charter and (
        (isinstance(event, TurnComplete) and not event.failed) or isinstance(event, TodoLoop)
    )


def _approval(event: ApprovalRequest) -> AlertText:
    given = without_named_secrets(event.summary)
    summary = call_words(given)
    # What the card warns of stands here too: Approve is below it (TD-5605).
    sandbox = event.sandbox
    warning = sandbox.line if sandbox is not None and sandbox.level != "full" else ""
    class_b = event.decision_class == "B"
    text = ". ".join(filter(None, (_call(summary), warning)))
    on_a_site = _ON_A_SITE in event.reason or bool(
        event.always_allow_label and event.always_allow_label.strip()
    )
    if on_a_site:
        whole = False
    elif summary == given:
        whole = shows_all(event.arguments, summary, warning=warning, diff=event.diff)
    else:
        # What a tool does in plain words says nothing of its arguments, nor of the site for
        # which the yes counts too.
        all_of_it = with_arguments(given, event.arguments)
        whole = all_of_it is not None and not (event.diff or warning)
        text = all_of_it if all_of_it is not None and whole else text
    return AlertText(
        "needs_you",
        "Approve?",
        text or f"The agent wants to run {event.tool_name}",
        event.tool_call_id,
        can_approve=class_b and whole,
        can_deny=class_b,
    )


def _call(summary: str) -> str:
    """The command alone where the card says "Run `…`": the title asks already."""
    command = _COMMAND.fullmatch(summary)
    return command.group(1) if command else summary


def shows_all(
    arguments: dict[str, Any], summary: str, *, warning: str = "", diff: str | None = None
) -> bool:
    """Whether an alert shows all that the call does, so that Approve may stand on it."""
    line = ". ".join(filter(None, (summary, warning)))
    return length(line) <= WHOLE_CHARS and not diff and _stands_whole(arguments, summary)


def _stands_whole(arguments: dict[str, Any], line: str) -> bool:
    """One short line with every text of the call in it, none of it hidden.

    A text counts only at a place of its own: "a" is in every path, and an
    empty text in every line, so a file that was to be emptied read as shown.
    """
    if not line or length(line) > WHOLE_CHARS or "\r" in line or "\n" in line:
        return False
    if REDACTED in line or has_hidden(line):
        return False
    texts = [
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        for value in arguments.values()
        if value is not None
        and value is not False
        and (isinstance(value, bool) or not isinstance(value, int | float))
    ]
    # Without the engine's own first word, which is no part of the call.
    rest = _FIRST_WORD.sub("", line, count=1)
    for text in sorted(texts, key=length, reverse=True):
        shown = text or '""'
        at = _place_of(shown, rest)
        if at < 0:
            return False
        rest = f"{rest[:at]}\0{rest[at + len(shown) :]}"
    return True


def _place_of(text: str, line: str) -> int:
    """Where *text* stands in *line* as a whole, not as a piece of a longer word."""
    at = line.find(text)
    while at >= 0:
        end = at + len(text)
        before = at > 0 and _in_word(text[0]) and _in_word(line[at - 1])
        after = end < len(line) and _in_word(text[-1]) and _in_word(line[end])
        if not before and not after:
            return at
        at = line.find(text, at + 1)
    return -1


def _in_word(char: str) -> bool:
    return char.isalnum() or char == "_"


def _banner(text: str) -> str:
    return keep_start(without_named_secrets(text.strip()), _BANNER_CHARS)
