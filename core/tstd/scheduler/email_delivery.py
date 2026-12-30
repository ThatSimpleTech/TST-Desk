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

from ..clip_text import keep_start
from ..data_writes import write_off_loop
from ..logging import get_logger
from ..notify.email import EmailNotifyError
from ..protocol import CardState, DaemonEvent
from ..turn_card import TITLES
from ..turn_report import TurnReport
from .history import set_run_delivery
from .models import DeliverTo, DeliveryStatus, Job, normalize_summary
from .store import transform_job

log = get_logger("tstd.scheduler.email")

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

    Nothing in it tells what the done-check thought of the report: the card says how the
    job ended, and the reason stands in the Plan pane (TD-5607).
    """
    report = TurnReport()
    for event in events:
        report.take(event)
    return report.text()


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
    card: CardState | None = None,
) -> None:
    """Deliver one receipt. Email uses the bound sender when there is one."""
    if card is not None and channel != "window":
        # The window shows the card's title beside the receipt; a message has only its
        # text. What stands below the title opens the receipt already.
        title = TITLES[card]
        summary = f"{title}\n{summary}"
        body = f"{title}\n{body.strip()}" if body and body.strip() else None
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
        return "failed", keep_start(f"{exc.error_class}: {exc.message}", 300, "")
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
