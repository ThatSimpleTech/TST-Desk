"""``wait_for``: keep the turn open until a command ends, a file is there or a time comes
(TD-5602).

The wait itself is :mod:`tstd.turn_wait`; here are the tool's definition and what the agent
reads when it is over.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import file_wait
from ..local_time import SentAt, sent_now
from ..protocol import AssistantModel
from ..turn_wait import AgentWait, WokenBy, kept_times, kept_wait, wait
from .boundary import windows_unsafe_reason
from .registry import Tool, ToolRegistry
from .results import HandlerRefusal
from .shell_job_tools import job_of, owner_of, read_text

if TYPE_CHECKING:
    from ..session import Session
    from ..shell_jobs import ShellJob


def _waited_file(arguments: Mapping[str, Any]) -> str | None:
    """The file that a call looks at, if it names one."""
    file = arguments.get("file")
    return file if isinstance(file, str) else None


def _in_workspace(arguments: Mapping[str, Any], workspace: Path) -> dict[str, Any]:
    """*arguments* with a file such as ``inbox/sales.csv`` as one of the *workspace*. A link
    stays one, so the wait sees it when it leads elsewhere."""
    file = _waited_file(arguments)
    if file is None or windows_unsafe_reason(file) is not None:
        return dict(arguments)
    return {**arguments, "file": str(workspace / file)}


def waited_before(session: object, tool_call_id: str, arguments: Mapping[str, Any]) -> bool:
    """Whether this call waited for this file already when a restart came."""
    from ..session import Session

    file, chat = _waited_file(arguments), session if isinstance(session, Session) else None
    kept = kept_wait(chat, tool_call_id) if chat is not None and file is not None else None
    return kept is not None and kept.get("file") == file


WAIT_FOR_TOOL = Tool(
    name="wait_for",
    description=(
        "Wait for a background job to end, for a file, or for a time, and then go on. Nothing "
        "runs and nothing is spent meanwhile, for minutes or hours; you go on sooner when the "
        "user writes. Use it instead of polling, sleeping or ending your turn while something "
        "you started still runs. Give job_id, file, minutes, or several: the first of them ends "
        "it. A file ends it once it is there and no longer grows, or, if it is there already, "
        "once it changes."
    ),
    parameters={
        "type": "object",
        "properties": {
            "job_id": {"type": "string", "description": "A job of the shell tool"},
            "file": {"type": "string", "minLength": 1, "description": "A path, as for fs_read"},
            "minutes": {"type": "number", "exclusiveMinimum": 0},
            "why": {
                "type": "string",
                "description": "What you wait for, in a few words the user understands. "
                "Leave it out only with file",
            },
        },
        "additionalProperties": False,
    },
    side_effect_class="auto",
    parallel_safe=False,
    mutates=False,
    read_path=_waited_file,
    paths_in=_in_workspace,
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
    file: str | None = None,
    minutes: float | None = None,
) -> str:
    """Wait for *job_id*, for *file*, for *minutes*, or for the first of them."""
    owner = owner_of(session)
    if job_id is None and file is None and minutes is None:
        raise HandlerRefusal("wait_for_nothing", "Give job_id, file, minutes, or several.")
    if minutes is not None and not (math.isfinite(minutes) and minutes > 0):
        raise HandlerRefusal("wait_for_nothing", "minutes must be more than 0.")
    job = job_of(owner, job_id) if job_id is not None else None
    now, kept = time.time(), kept_wait(owner, tool_call_id)
    # The same time as before a restart, not so many minutes anew.
    began, until = kept_times(kept) or (
        now,
        now + minutes * 60 if minutes is not None else None,
    )
    looks = None
    if file is not None:
        asked = _model_asked_at(owner)
        looks = await asyncio.to_thread(file_wait.begin, file, owner.workspace_path, kept, asked)
    waiting = AgentWait(tool_call_id, why, job, until, began, looks)
    by = await wait(owner, waiting)
    if by == "stop":
        return await _stopped(owner, job)
    said = []
    if by not in ("job", "file"):
        here = await asyncio.to_thread(sent_now, owner.person_zone)
        said.append(_said(waiting, by, here))
    if looks is not None:
        if by != "file":
            await asyncio.to_thread(looks.refresh)
        said.append(looks.said())
    if job is not None:
        said.append(await read_text(job))
    return "\n".join(said)


def _model_asked_at(owner: Session) -> float:
    """When the model was last asked, falling back to ``turn.json`` or the event log on resume."""
    if math.isfinite(owner.model_asked_at):
        return owner.model_asked_at
    place = owner.turn_place
    if place is not None:
        asked = place.file.spent.get("asked")
        if isinstance(asked, int | float) and math.isfinite(asked):
            return float(asked)
    for event in reversed(owner.event_log.all_events):
        if isinstance(event, AssistantModel) and event.ts:
            return event.ts
    return owner.model_asked_at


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


__all__ = ["WAIT_FOR_TOOL", "register_wait_for_tool", "wait_for", "waited_before"]
