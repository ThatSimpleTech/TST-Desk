"""Email delivery for a finished scheduled run (TD-3820).

``deliver`` stays ``(channel, summary)`` so every injected test fake
keeps working. The daemon binds a sender for the tick and for Run now.
When that sender is unset, email falls through to ``deliver`` and the
fake records the channel. A send that fails is stamped on the job and
on the history line. It does not change ``last_status``.

What a finished turn sends, on every channel, is its report. Notices
(late, parked, a missed follow-on) have no transcript, so they email the
same line the other channels already get.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from contextvars import ContextVar, Token
from datetime import datetime
from pathlib import Path
from typing import Protocol

from ..data_writes import write_off_loop
from ..logging import get_logger
from ..notify.email import EmailNotifyError
from ..protocol import DaemonEvent, StopCheck, TurnOutcome, UserTurn
from ..turn_outcome import FROM_BEFORE, NEED_TEXT_CHARS, ending_line
from ..turn_report import TurnReport, holds
from .history import set_run_delivery
from .models import DeliverTo, DeliveryStatus, Job, normalize_summary
from .store import transform_job

log = get_logger("tstd.scheduler.email")

#: What a message says of a text that the done-check did not accept.
STILL_FAILS = "The done-check still fails: {items}."
NOT_ACCEPTED = "The done-check sent this text back ({items}):"
WRITTEN_SINCE = "Written after that:"

DeliverFn = Callable[[DeliverTo, str], Awaitable[None]]


class JobEmailSender(Protocol):
    """One report to the job's address. The daemon closes over its config."""

    async def __call__(self, job: Job, body: str, when: datetime) -> None: ...


_EMAIL_SENDER: ContextVar[JobEmailSender | None] = ContextVar(
    "tstd_job_email_sender",
    default=None,
)


def bind_email_sender(sender: JobEmailSender) -> Token[JobEmailSender | None]:
    """Bind *sender* for this task and for tasks it creates."""
    return _EMAIL_SENDER.set(sender)


def reset_email_sender(token: Token[JobEmailSender | None]) -> None:
    _EMAIL_SENDER.reset(token)


def final_assistant_text(events: Iterable[DaemonEvent]) -> str:
    """What a job sends: its report, once (``turn_report.py``), "" when it said nothing.

    A text the done-check did not accept says so (TD-5579): a message has only its text,
    and the refused report went out as if it had passed. One that it accepted later, said
    again or as it stood, does not (TD-5605).
    """
    report = TurnReport()
    judged = TurnReport()  # what the check reads: after a refusal, what is written since
    refused: list[str] = []  # the report as it stood when an item in words last failed it
    items = ""
    still = False
    for event in events:
        report.take(event)
        judged.take(event)
        if isinstance(event, UserTurn) and event.steer is None:
            refused, still = [], False
        if not isinstance(event, StopCheck):
            continue
        failing = [item for item in event.items if item.decided and not item.passed]
        still = event.outcome == "failed"
        words = any(item.via == "worker" for item in failing)
        if still or words:
            items = "; ".join(item.item[:NEED_TEXT_CHARS] for item in failing)
            refused = report.parts()
        if words:
            judged.begin_again()
        elif event.outcome == "passed":
            accepted = judged.parts()
            refused = [t for t in refused if not any(holds(one, t) for one in accepted)]
    parts = report.parts()
    if still:
        return "\n\n".join([STILL_FAILS.format(items=items), *parts])
    old = [part for part in parts if any(holds(text, part) for text in refused)]
    since = [part for part in parts if part not in old]
    if not old:
        return "\n\n".join(parts)
    said = [NOT_ACCEPTED.format(items=items), *old]
    if since:
        said += [WRITTEN_SINCE, *since]
    return "\n\n".join(said)


async def deliver_job(
    deliver: DeliverFn,
    data_dir: Path,
    job: Job | None,
    channel: DeliverTo,
    summary: str,
    when: datetime,
    *,
    body: str | None = None,
    started_at: str | None = None,
    job_id: str | None = None,
    outcome: TurnOutcome | None = None,
) -> None:
    """Deliver one receipt. Email uses the bound sender when there is one."""
    ending = ending_line(outcome, []) if channel != "window" else None
    if ending is not None and not summary.startswith((f"{ending}:", ending + FROM_BEFORE)):
        # The window shows how a job ended beside the receipt; a message has
        # only its text. One that names what is left opens with that already.
        summary = f"{ending}\n{summary}"
        body = f"{ending}\n\n{body.strip()}" if body and body.strip() else None
    if channel != "email" or (job is None and job_id is None):
        await deliver(channel, summary)
        return
    current = job
    if current is None and job_id is not None:
        from .store import get_job

        current = await asyncio.to_thread(get_job, data_dir, job_id)
    if current is None:
        await deliver(channel, summary)
        return
    text = body.strip() if body and body.strip() else summary
    status, error = await _send_email(deliver, current, text, when)
    stamp_id = current.id
    if started_at is not None:
        await write_off_loop(_stamp, data_dir, stamp_id, started_at, status, error)


async def _send_email(
    deliver: DeliverFn,
    job: Job,
    text: str,
    when: datetime,
) -> tuple[DeliveryStatus, str | None]:
    sender = _EMAIL_SENDER.get()
    try:
        if sender is None:
            await deliver("email", text)
        else:
            await sender(job, text, when)
    except EmailNotifyError as exc:
        log.warning(
            "scheduled email delivery failed",
            extra={"extra_fields": {"job_id": job.id, "error_class": exc.error_class}},
        )
        return "failed", f"{exc.error_class}: {exc.message}"[:300]
    except Exception as exc:
        log.warning(
            "scheduled email delivery failed",
            extra={"extra_fields": {"job_id": job.id, "error_class": type(exc).__name__}},
        )
        return "failed", f"{type(exc).__name__}: send failed"
    return "ok", None


def _stamp(
    data_dir: Path,
    job_id: str,
    started_at: str,
    status: DeliveryStatus,
    error: str | None,
) -> None:
    """History line first, then the row. Neither write touches ``last_status``."""
    safe = normalize_summary(error) if error else None
    set_run_delivery(data_dir, job_id, started_at, status, safe)

    def mutate(current: Job) -> Job:
        return current.model_copy(
            update={"last_delivery": status, "last_delivery_error": safe},
        )

    transform_job(data_dir, job_id, mutate)
