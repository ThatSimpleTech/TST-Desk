"""``shell_job_output`` and ``shell_job_stop``: read and end background jobs (TD-5137).
``wait_for.py`` waits for one.

Both reach only the calling session's own jobs, which ``shell`` started
under an approval (or the read-only list). Reading touches nothing but the
daemon's buffer, and stopping kills only a process group this session
started, so the classifier's ``shell-job`` rule puts both in Class A.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..full_output import FullOutput
from ..shell_jobs import READ_MAX_CHARS, JobOutput, ShellJob
from ..turn_wait import LOST
from .registry import Tool, ToolRegistry
from .results import HandlerRefusal, call_result_chars
from .shell_output import cut_marker, split_room

if TYPE_CHECKING:
    from ..session import Session

#: Longest a read may wait for new output, so a turn never parks on a quiet job.
MAX_WAIT_SECS = 30

SHELL_JOB_OUTPUT_TOOL = Tool(
    name="shell_job_output",
    description=(
        "Read a background shell job's output since your last read, and its status. "
        "No job_id lists the jobs."
    ),
    parameters={
        "type": "object",
        "properties": {
            "job_id": {"type": "string"},
            "wait_secs": {
                "type": "integer",
                "minimum": 0,
                "maximum": MAX_WAIT_SECS,
                "description": "Wait this long for new output first",
            },
        },
        "additionalProperties": False,
    },
    side_effect_class="auto",
    parallel_safe=False,
    mutates=False,
)

SHELL_JOB_STOP_TOOL = Tool(
    name="shell_job_stop",
    description="Stop a background shell job and its whole process group.",
    parameters={
        "type": "object",
        "properties": {
            "job_id": {"type": "string"},
        },
        "required": ["job_id"],
        "additionalProperties": False,
    },
    side_effect_class="auto",
    parallel_safe=False,
    mutates=False,
)

#: Room for the lines a page of output has around it when there is no file.
_PAGE_LINES_CHARS = 200


def register_shell_job_tools(registry: ToolRegistry) -> None:
    """Register ``shell_job_output`` and ``shell_job_stop``. Call from ``create_registry``."""
    registry.register(SHELL_JOB_OUTPUT_TOOL)
    registry.register(SHELL_JOB_STOP_TOOL)


def owner_of(session: object) -> Session:
    """The session whose jobs these are."""
    # Imported here: session -> tools would cycle.
    from ..session import Session

    if not isinstance(session, Session):
        raise HandlerRefusal("shell_job_unavailable", "Background jobs need an active session.")
    return session


def job_of(owner: Session, job_id: str) -> ShellJob:
    """*owner*'s job of that name, or the refusal that names those it has."""
    job = owner.shell_jobs.get(job_id)
    if job is None:
        known = ", ".join(j.job_id for j in owner.shell_jobs.list()) or "none"
        raise HandlerRefusal(
            "shell_job_not_found", f"No background job {job_id!r} in this session (jobs: {known})."
        )
    return job


def _status_line(job: ShellJob) -> str:
    if job.status == "exited":
        return f"{job.job_id}: exited with code {job.exit_code}"
    return f"{job.job_id}: {job.status}"


async def read_text(job: ShellJob) -> str:
    """How *job* stands, and what it printed that the agent has not read."""
    if job.status != "running":
        job.untold = False
    if job.status == "lost" and job.full is None:
        return f"{_status_line(job)}\n{LOST}"
    lines = [_status_line(job), *job.said.splitlines(), "── new output ──"]
    cap = call_result_chars() or READ_MAX_CHARS
    room = min(READ_MAX_CHARS, cap - sum(len(line) + 1 for line in lines))
    if (job.output.dropped or job.output.unread > room) and job.full is not None:
        ended = job.status != "running"
        if await job.full.save(ended=ended) is None:
            return "\n".join([*lines, *_both_ends(job.output, job.full, room)])
        # No file to name: page through it, so nothing still held is lost.
        room -= _PAGE_LINES_CHARS
    text, dropped = job.output.read(room)
    if dropped:
        lines.insert(1, f"[{dropped} older characters were dropped before this read]")
    lines.append(text or "(none)")
    if job.output.unread:
        lines.append(f"[{job.output.unread} more characters; call shell_job_output again]")
    return "\n".join(lines)


def _both_ends(output: JobOutput, full: FullOutput, room: int) -> list[str]:
    """The start and the end of the new output, which is then read (TD-5499).

    The end is where the answer is, and the file has what is left out. Both
    streams are one text here, so a long end of one can push out the end of
    the other, which is then added after it.
    """
    new = output.dropped + output.unread
    room -= len(cut_marker(new, new, full, None)) + 2
    head, left_out, tail = output.ends(*split_room(room))
    after: list[str] = []
    for stream, end in output.buried(tail):
        end = end[-(room // 4) :]
        if end not in head:
            after += [f"── the end of {stream}, from before that ──", end]
    if after:
        room -= sum(len(line) + 1 for line in after)
        head, left_out, tail = output.ends(*split_room(room))
    output.mark_read()
    shown = [head, cut_marker(left_out, new, full, None), tail, *after]
    return [part for part in shown if part]


async def shell_job_output(
    *, session: object, tool_call_id: str = "", job_id: str | None = None, wait_secs: int = 0
) -> str:
    """New output of *job_id*, or the session's job list when it is omitted."""
    owner = owner_of(session)
    if job_id is None:
        jobs = owner.shell_jobs.list()
        if not jobs:
            return "No background jobs in this session."
        for job in jobs:
            job.untold = False
        return "\n".join(f"{_status_line(j)} — {j.command}" for j in jobs)
    job = job_of(owner, job_id)
    wait = max(0, min(int(wait_secs), MAX_WAIT_SECS))
    if wait:
        await job.wait_for_change(float(wait))
    return await read_text(job)


async def shell_job_stop(*, session: object, tool_call_id: str = "", job_id: str) -> str:
    """Kill *job_id*'s process group and return its unread output."""
    owner = owner_of(session)
    job = job_of(owner, job_id)
    if job.status != "running":
        return await read_text(job)
    note = await owner.shell_jobs.stop(job)
    text = await read_text(job)
    return f"{note}\n{text}" if note else text
