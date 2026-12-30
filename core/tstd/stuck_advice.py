"""A stronger model's advice on a job that is still not right.

The app itself asks, once a turn, when the todo loop (``todo_loop.py``) finds
the job stuck: before its last review round, when the agent gives up earlier
while a check still fails, or before the turn pauses with items open. A weak
model rarely calls ``consult`` when it should, so this does not wait for it to.

The stronger model is the team's brain, when it is another model than the one
doing the work. It gets what ``consult`` may send, no more: a question and a
context within the same sizes, here written by the app from what it already
holds (the request, the goal, the list, the checks that fail with the end of
their output, the changes made). Secrets are taken out before it is sent, and
out of the answer. Its answer is text for the working model to weigh: it runs
nothing, approves nothing and changes no rule.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .autonomy.dod import last_assistant_text
from .config import ModelConfig, TierConfig, TierName
from .local_worker import effective_tier, session_is_cu_heavy
from .logging import redact_secrets
from .stop_check import _turn_request, clip_detail
from .task_list import render_tasks
from .todo_notes import ADVICE_PROMPT
from .tools.consult import CONTEXT_CHAR_CAP, _request, adviser_config, ask_adviser
from .tools.results import HandlerRefusal

if TYPE_CHECKING:
    from .job_checks import JobChecks, LeftCheck
    from .session import Session

#: How much of the context each part may take; the changes get what is left.
_REQUEST_CHARS = 2_000
_LIST_CHARS = 3_000
_REPLY_CHARS = 1_000
#: The checks sent, failing ones first and the latest before the others, each with the start
#: and the end of its output.
_CHECKS_SENT = 3


@dataclass(frozen=True)
class Adviser:
    """The stronger model of the chat's setup, and the tier it would advise."""

    model: str
    cfg: TierConfig
    acting: TierName


def adviser_for(session: Session) -> Adviser | None:
    """The setup's stronger model, or None when there is none to ask.

    A team's brain is its stronger model: it plans, the worker does the work.
    None when the brain does the work itself, when both are the same model on
    the same server (also when the worker runs on a backup that is the brain's
    model), when ``consult.tiers`` does not let the acting tier ask, and when a
    spend, time or call cap is reached.
    """
    if session.delegate_depth >= 1:
        return None
    config = getattr(session.delegate_runtime, "config", None)
    acting = session.acting_tier
    if not isinstance(config, ModelConfig) or acting is None or acting == "brain":
        return None
    if not config.consult.allows(acting):
        return None
    try:
        brain, model = adviser_config(session, "brain")
    except HandlerRefusal:
        return None
    working = effective_tier(config, acting, cu_heavy=session_is_cu_heavy(session))
    if session.turn_backups is not None:
        working = session.turn_backups.peek(acting, working)
    same_server = brain.base_url.rstrip("/") == working.base_url.rstrip("/")
    if model == working.slug and same_server:
        return None
    return Adviser(model, brain, acting)


def advice_context(session: Session, work: JobChecks) -> str:
    """What the stronger model sees, within ``consult``'s size, secrets taken out."""
    from .autonomy.verify import turn_diffs

    def part(title: str, text: str, limit: int | None = None) -> str:
        # Taken out before the cut: a key cut short is not found any more.
        text = redact_secrets(text).strip()
        return f"## {title}\n{clip_detail(text, limit) if limit else text}" if text else ""

    goal = session.work_goal
    parts = [part("What the user asked", _turn_request(session.conversation), _REQUEST_CHARS)]
    if goal is not None:
        aim = f"Request: {goal.request}\nQuality: {goal.quality}\nCheck: {goal.check}"
        parts.append(part("The agent's goal", aim))
    parts.append(part("Its todo list", render_tasks(session.task_list), _LIST_CHARS))
    for check in [*reversed(work.failing), *reversed(work.unsettled)][:_CHECKS_SENT]:
        parts.append(part(_named(check), check.output or "(it printed nothing)"))
    parts.append(part("Its last reply", last_assistant_text(session.conversation), _REPLY_CHARS))
    text = "\n\n".join(p for p in parts if p)
    return text + _changes(turn_diffs(session), CONTEXT_CHAR_CAP - len(text))


def _named(check: LeftCheck) -> str:
    """The check as a heading: its command, its result and what happened since."""
    since = " Nothing says whether it still fails." if check.failed and check.unsettled else ""
    since += " Files were changed after it." if check.edited else ""
    said = "Failed" if check.failed else "Not settled"
    return redact_secrets(f"{said}: `{check.command}` {check.reason}.{since}")


def _changes(diffs: Sequence[str], room: int) -> str:
    """The turn's latest file changes that fit in *room*, in the order they were made."""
    head = "\n\n## Files it changed this turn, latest last\n"
    room -= len(head)
    kept: list[str] = []
    for diff in reversed(diffs):
        text = redact_secrets(diff).strip()
        if not kept:
            text = clip_detail(text, room)  # the latest is always there
        if len(text) + 1 > room and kept:
            break
        kept.insert(0, text)
        room -= len(text) + 1
    return head + "\n".join(kept) if kept else ""


async def ask_for_advice(session: Session, adviser: Adviser, work: JobChecks, question: str) -> str:
    """The stronger model's advice; "" when it gave none.

    Raises :class:`~tstd.tools.results.HandlerRefusal` as ``consult`` does when
    the call failed or the user pressed Stop. It is the app's call, so it does
    not count against ``consult.max_per_turn``.
    """
    request = _request(
        adviser.model,
        adviser.cfg,
        "brain",
        adviser.acting,
        question,
        advice_context(session, work),
        prompt=ADVICE_PROMPT,
    )
    counted_as = session.delegate_runtime.config.tier(adviser.acting).slug
    return await ask_adviser(session, "brain", adviser.cfg, request, counted_as)
