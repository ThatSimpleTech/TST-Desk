"""Background shell jobs: start one, adopt a command that outlives its time (TD-5137).

``shell`` with ``background: true`` runs here: the command is checked and
classified exactly like a foreground one (it is the same ``shell`` call), it
starts under the same environment, memory cap and process group, and its
output goes to a :class:`~tstd.shell_jobs.ShellJob` instead of the result.
A command that reaches its time reaches :func:`adopt_job` from the foreground
path, unless ``on_timeout: "kill"`` was asked for: the running command and its
readers move to a job, and the result returns with what it printed so far.

Every kind of session may hold one (TD-5602). What still runs when a helper, a
scheduled run, ``tst run`` or an unattended run is over is stopped then:
nobody would read or stop it any more.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from .. import shell_sandbox
from ..autonomy import containers
from ..full_output import FullOutput
from ..proc_lifecycle import reap_subprocess, retain_subprocess_transport
from ..session import Session
from ..shell_jobs import ShellJob
from ..shell_watch import ShellWatch
from ..turn_wait import ends_with_the_turn, job_ended
from . import shell_memory
from .covered import running_call
from .results import HandlerRefusal
from .shell import (
    _drain,
    _kill_process_group_offloaded,
    _Route,
    sandbox_note,
    shell_env,
    spawn_shell,
    watched,
)
from .shell_output import StreamCapture

_REAP_SECS = 5.0
#: Told in an unattended run, whose commands have a container each (``autonomy/containers.py``).
SERVES = "While it runs, your other commands reach what it serves on localhost."
_log = logging.getLogger(__name__)


async def _kill_and_reap(proc: asyncio.subprocess.Process) -> str | None:
    """Kill the job's process group and wait for the leader to exit."""
    note = await _kill_process_group_offloaded(proc)
    if proc.returncode is None and note is None:
        await reap_subprocess(proc, timeout=_REAP_SECS)
    return note


def _new_job(session: Session, command: str, proc: asyncio.subprocess.Process) -> ShellJob:
    jobs = session.shell_jobs
    job = jobs.new_job(command, lambda: _kill_and_reap(proc), running_call(), proc.pid)
    job.full = FullOutput(session.scratch_path, job.job_id)
    containers.stays(proc)
    job.container = containers.row(proc)
    return job


async def _watch(
    session: Session,
    job: ShellJob,
    proc: asyncio.subprocess.Process,
    work: asyncio.Future[Any],
    guard: shell_sandbox.GuardSnapshot | None = None,
    watch: ShellWatch | None = None,
) -> None:
    """Wait for the command to end by itself, then mark the job exited.

    A sandboxed job's guarded names are checked once it ends, however it
    ended (TD-5138); what was moved aside is noted in the job's output.
    """
    try:
        with contextlib.suppress(asyncio.CancelledError):
            await work
    finally:
        retain_subprocess_transport(proc)
        if guard is not None:
            for note in shell_sandbox.guard_restore(session.workspace_path, guard):
                _log.warning("%s", note)
                await job.add(f"\n[{note}]\n")
    if watch is not None:
        job.said = await asyncio.to_thread(watch.says, proc.returncode)
    if job.full is not None:
        await job.full.finish()
    await session.shell_jobs.finished(job, proc.returncode)
    if session.undo is not None:
        session.undo.job_ended(job.call_id)
    await job_ended(session, job)


async def start_job(
    session: Session, command: str, *, sandboxed: bool = False, tool_call_id: str = ""
) -> str:
    """Start *command* as a background job and return the job id line.

    *sandboxed* runs it in the interactive shell sandbox (TD-5138).
    """
    refusal = session.shell_jobs.refusal()
    if refusal is not None:
        raise HandlerRefusal("shell_job_refused", refusal)
    guard = shell_sandbox.guard_snapshot(session.workspace_path) if sandboxed else None
    cap = await shell_memory.plan_cap(session, shell_env(session))
    watch = watched(session, command)
    try:
        proc = await spawn_shell(
            session,
            command,
            cap,
            sandboxed=sandboxed,
            guard=guard,
            tool_call_id=tool_call_id,
            watch=watch,
        )
    except BaseException:
        if watch is not None:
            watch.close()
        raise
    stdout, stderr = proc.stdout, proc.stderr
    if stdout is None or stderr is None:  # pragma: no cover — PIPE guarantees both
        retain_subprocess_transport(proc)
        raise ValueError("shell pipes were not created")
    job = _new_job(session, command, proc)
    route = _Route(job=job)
    # The captures are never read: the route sends every chunk to the job.
    unused = StreamCapture(cap=0)
    work = asyncio.gather(
        _drain(stdout, "stdout", session, "", unused, route),
        _drain(stderr, "stderr", session, "", unused, route),
        proc.wait(),
    )
    job.watcher = asyncio.create_task(
        _watch(session, job, proc, work, guard, watch), name=job.job_id
    )
    await session.shell_jobs.add(job)
    sandbox = f"\n{sandbox_note(session)}" if sandboxed else ""
    if session.contained:
        sandbox = f"\n{SERVES}"
    return (
        f"started background job {job.job_id} (pid {proc.pid}).\n"
        f"Read its output with shell_job_output job_id={job.job_id}; wait for its end with "
        f"wait_for job_id={job.job_id}; end it with shell_job_stop job_id={job.job_id}. "
        f"{_ends_with(session)}"
        f"{sandbox}"
    )


async def adopt_job(
    session: Session,
    command: str,
    proc: asyncio.subprocess.Process,
    work: asyncio.Task[None],
    route: _Route,
    timeout_secs: int,
    *,
    guard: shell_sandbox.GuardSnapshot | None = None,
    watch: ShellWatch | None = None,
) -> str:
    """Move a command that outlived its time to a job. Returns the result header.

    Also when as many run already as the agent may start (TD-5602). Sets ``route.job`` only
    when the job was made: not in a session that has ended, where the caller kills the
    command and the header is empty.
    """
    if session.shell_jobs.closed:
        return ""
    job = _new_job(session, command, proc)
    route.job = job
    if watch is not None:
        watch.kept = True  # the job reads it when it ends
    job.expected = True
    job.watcher = asyncio.create_task(
        _watch(session, job, proc, work, guard, watch), name=job.job_id
    )
    await session.shell_jobs.add(job)
    return (
        f"still running after {timeout_secs}s — moved to background job {job.job_id}, where it "
        f"goes on. The output so far is below. wait_for job_id={job.job_id} waits for its end, "
        f"shell_job_output job_id={job.job_id} reads what comes next, and if it hangs, "
        f"shell_job_stop job_id={job.job_id} ends it."
    )


def _ends_with(session: Session) -> str:
    """What ends the job at the latest."""
    if session.delegate_depth > 0:
        return "It stops when you hand in your report."
    if session.autonomy or ends_with_the_turn(session):
        return "It stops when this run ends."
    return "It stops when the session ends."
