"""``wait_for``: keep the turn open until a command ends or a time comes (TD-5602).

The wait itself is :mod:`tstd.turn_wait`; here are the tool's definition and what the agent
reads when it is over.
"""

from __future__ import annotations

import asyncio
import math
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ..local_time import SentAt, sent_now
from ..turn_wait import AgentWait, WokenBy, kept_times, wait
from .registry import Tool, ToolRegistry
from .results import HandlerRefusal
from .shell_job_tools import job_of, owner_of, read_text

if TYPE_CHECKING:
    from ..session import Session
    from ..shell_jobs import ShellJob

WAIT_FOR_TOOL = Tool(
    name="wait_for",
    description=(
        "Wait for a background job to end, or for a time, and then go on. Nothing runs and "
        "nothing is spent meanwhile, for minutes or hours; you go on sooner when the user "
        "writes. Use it instead of polling, sleeping or ending your turn while something you "
        "started still runs. Give job_id, minutes, or both: then the first of the two ends it."
    ),
    parameters={
        "type": "object",
        "properties": {
            "job_id": {"type": "string", "description": "A job of the shell tool"},
            "minutes": {"type": "number", "exclusiveMinimum": 0},
            "why": {
                "type": "string",
                "description": "What you wait for, in a few words the user understands",
            },
        },
        "required": ["why"],
        "additionalProperties": False,
    },
    side_effect_class="auto",
    parallel_safe=False,
    mutates=False,
)


def register_wait_for_tool(registry: ToolRegistry) -> None:
    """Register ``wait_for``. Call from ``create_registry``."""
    registry.register(WAIT_FOR_TOOL)


async def wait_for(
    *,
    session: object,
    tool_call_id: str = "",
    why: str = "",
    job_id: str | None = None,
    minutes: float | None = None,
) -> str:
    """Wait for *job_id*, for *minutes*, or for the first of the two."""
    owner = owner_of(session)
    if job_id is None and minutes is None:
        raise HandlerRefusal("wait_for_nothing", "Give job_id, minutes, or both.")
    if minutes is not None and not (math.isfinite(minutes) and minutes > 0):
        raise HandlerRefusal("wait_for_nothing", "minutes must be more than 0.")
    job = job_of(owner, job_id) if job_id is not None else None
    now = time.time()
    # The same time as before a restart, not so many minutes anew.
    began, until = kept_times(owner, tool_call_id) or (
        now,
        now + minutes * 60 if minutes is not None else None,
    )
    waiting = AgentWait(tool_call_id, why, job, until, began)
    by = await wait(owner, waiting)
    if by == "stop":
        return await _stopped(owner, job)
    if job is not None and by == "job":
        return await read_text(job)
    here = await asyncio.to_thread(sent_now, owner.person_zone)
    said = _said(waiting, by, here)
    return said if job is None else f"{said}\n{await read_text(job)}"


async def _stopped(owner: Session, job: ShellJob | None) -> str:
    """Stop ends the command that the turn waited for, as it ends one that runs in the turn."""
    if job is None or owner.cancel_requested or job.status != "running":
        return "stopped — the wait ended"
    note = await owner.shell_jobs.stop(job)
    return f"stopped — {note or f'{job.job_id} was ended with it'}"


def _said(waiting: AgentWait, by: WokenBy, now: SentAt) -> str:
    if by == "time":
        return f"The time is up: it is {now.local()} now."
    waited = now.at.timestamp() - waiting.began
    minutes = round(waited / 60)
    long = f"{minutes} min" if minutes else f"{round(waited)} s"
    end = ""
    if waiting.until is not None:
        until = SentAt(datetime.fromtimestamp(waiting.until, UTC), now.zone)
        end = f" It would have lasted until {until.local()}."
    if by == "message":
        return f"The user wrote, so the wait ended after {long}. Their message follows.{end}"
    return f"The user pressed Go on now after {long}: go on without waiting.{end}"


__all__ = ["WAIT_FOR_TOOL", "register_wait_for_tool", "wait_for"]
