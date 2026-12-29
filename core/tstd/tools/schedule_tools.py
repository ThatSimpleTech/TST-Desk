"""``schedule_propose`` and ``schedule_list`` (TD-5263, TD-5602).

The agent can draft a scheduled job, or a change to one of this workspace's,
and can read those. It cannot create, change or delete one:
``schedule_propose`` writes nothing, and the person's Save on the card is the
only thing that does.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

from .registry import Tool, ToolRegistry
from .results import HandlerRefusal

if TYPE_CHECKING:
    from ..scheduler.models import Job

SCHEDULE_PROPOSE_TOOL = Tool(
    name="schedule_propose",
    description=(
        "Propose a scheduled job in this workspace, or with job_id a change to one. Saves "
        "nothing: the user sees a card and only their Save creates or changes the job. Use "
        "only when the user asked for something to run later or repeatedly, or for another "
        "time, other work or a stop of what does. Don't retry or ask again while they decide."
    ),
    parameters={
        "type": "object",
        "properties": {
            "instruction": {
                "type": "string",
                "minLength": 1,
                "maxLength": 4000,
                "description": (
                    "What the scheduled run should do, written so it makes sense with no "
                    "chat history. Required for a new job."
                ),
            },
            "cadence": {
                "type": "string",
                "description": (
                    "Repeat rule: 'every 2 hours', 'weekdays at 7:45', or cron like "
                    "'45 7 * * 1-5'. Read in timezone. Omit for a one-off."
                ),
            },
            "run_at": {
                "type": "string",
                "description": (
                    "Local ISO date and time for a one-off run, e.g. 2026-05-04T09:00, read "
                    "in timezone. Give cadence or run_at, not both."
                ),
            },
            "timezone": {
                "type": "string",
                "description": (
                    "IANA zone, e.g. Europe/London. Omit for the user's own zone, the one "
                    "their message was sent from."
                ),
            },
            "job_id": {
                "type": "string",
                "description": (
                    "The id of a job from schedule_list, to change it. Give only what changes."
                ),
            },
            "stop": {
                "type": "boolean",
                "description": "With job_id alone: pause that job. The user can resume it.",
            },
        },
        "additionalProperties": False,
    },
    side_effect_class="auto",
    parallel_safe=False,
    mutates=False,
)

SCHEDULE_LIST_TOOL = Tool(
    name="schedule_list",
    description=(
        "List this workspace's scheduled jobs: id, when it runs, next run, whether it is "
        "paused, and the last result."
    ),
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
    side_effect_class="auto",
    parallel_safe=True,
    mutates=False,
)

LIST_CAP = 50
_INSTRUCTION_SHOWN = 200
_UNAVAILABLE = "Scheduling is not available in this session."


def register_schedule_tools(registry: ToolRegistry) -> None:
    registry.register(SCHEDULE_PROPOSE_TOOL)
    registry.register(SCHEDULE_LIST_TOOL)


async def schedule_propose(
    *,
    session: object,
    tool_call_id: str = "",
    instruction: str = "",
    cadence: str | None = None,
    run_at: str | None = None,
    timezone: str | None = None,
    job_id: str = "",
    stop: bool = False,
    data_dir: object = None,
) -> str:
    """Park a draft and emit ``schedule_proposal``. Writes nothing."""
    # Imported here: scheduler.proposals -> session -> tools would cycle.
    from ..scheduler.proposals import ScheduleRefusal, change_from, draft_from, propose
    from ..session import Session

    if not isinstance(session, Session) or not session.workspace_path:
        raise HandlerRefusal("schedule_unavailable", _UNAVAILABLE)
    try:
        if job_id:
            if not isinstance(data_dir, Path):
                raise HandlerRefusal("schedule_unavailable", _UNAVAILABLE)
            found = await asyncio.to_thread(_jobs_of, data_dir, session.project_path)
            job = next((j for j in found if j.id == job_id), None)
            if job is None:
                raise HandlerRefusal(
                    "job_not_found",
                    f"No job {job_id} in this workspace. schedule_list shows them with their ids.",
                )
            parked = change_from(
                session,
                job,
                instruction=instruction,
                cadence=cadence,
                run_at=run_at,
                timezone=timezone,
                stop=stop,
                tool_call_id=tool_call_id,
            )
        elif stop:
            raise HandlerRefusal("bad_request", "Give the job_id of the job to stop.")
        else:
            parked = draft_from(
                session,
                instruction=instruction,
                cadence=cadence,
                run_at=run_at,
                timezone=timezone,
                tool_call_id=tool_call_id,
            )
    except ScheduleRefusal as refusal:
        raise HandlerRefusal(refusal.code, refusal.message) from None
    await propose(session, parked)
    so_far = f"Job {job_id} is as it was" if job_id else "Nothing was scheduled"
    return (
        f"Proposed (proposal {parked.proposal_id}). {so_far}. The user saves "
        "or dismisses it on the card. Carry on."
    )


def _jobs_of(data_dir: Path, project: str) -> list[Job]:
    """The jobs of this project; never another's."""
    from ..scheduler.store import list_jobs

    here = Path(project).resolve()

    def same(job: Job) -> bool:
        try:
            return Path(job.workspace).resolve() == here
        except OSError:
            return False

    return [job for job in list_jobs(data_dir) if same(job)]


def _rows(data_dir: Path, project: str) -> list[str]:
    rows: list[str] = []
    for job in _jobs_of(data_dir, project):
        when = job.cadence or (f"once at {job.next_run}" if job.next_run else "not set")
        text = " ".join(job.instruction.split())
        if len(text) > _INSTRUCTION_SHOWN:
            text = text[: _INSTRUCTION_SHOWN - 1] + "…"
        rows.append(
            f"- {job.id}: {when}; next {job.next_run or 'none'}; "
            f"{'paused' if job.paused else 'on'}; last {job.last_status or 'never run'}: {text}"
        )
        if len(rows) == LIST_CAP:
            break
    return rows


async def schedule_list(*, session: object, tool_call_id: str = "", data_dir: object = None) -> str:
    """This workspace's jobs, from the daemon's own store. Never another workspace's."""
    from ..session import Session

    if not isinstance(session, Session) or not isinstance(data_dir, Path):
        raise HandlerRefusal("schedule_unavailable", _UNAVAILABLE)
    rows = await asyncio.to_thread(_rows, data_dir, session.project_path)
    if not rows:
        return "No scheduled jobs in this workspace."
    return "\n".join(rows)
