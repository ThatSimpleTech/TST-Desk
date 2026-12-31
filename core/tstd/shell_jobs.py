"""Background shell jobs a session owns (TD-5137).

``shell`` with ``background: true``, or a command that outlives its time, leaves its
process running and hands it to the session's :class:`ShellJobs`. The model reads what
the job printed since its last read with ``shell_job_output``, waits for its end with
``wait_for`` and ends it with ``shell_job_stop``. When it ends by itself, the model is told
(``turn_wait.py``). The daemon owns the jobs, as it owns the session (AGENTS directive 5):
a job outlives the window, never the session. Ending the session (cancel, delete, daemon
shutdown) kills every job's process group; a run that nobody watches, and a helper, leave
none behind either (:meth:`ShellJobs.stop_running`).

A crash kills nothing. So the process of each job is kept with the chat (*keep*), and the
next start ends exactly those (``left_processes.py``).

This module knows nothing about processes: the shell tool hands each job a
``kill`` callback and a watcher task, so the session can import it without
pulling in the tools package. Every change logs one ``shell_jobs`` event with
the whole list, which is what the window shows.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, field
from typing import Any

from .clip_text import keep_end, keep_start
from .full_output import FullOutput
from .in_time import in_time
from .left_processes import LeftProcess, end_left
from .logging import get_logger
from .protocol import AssistantModel, DaemonEvent, ShellJobInfo, ShellJobStatus
from .protocol import ShellJobs as ShellJobsEvent

log = get_logger(__name__)

#: Running jobs one session may hold at once. A dev server, a watch build
#: and a log tail fit; a loop that keeps starting jobs is refused.
MAX_RUNNING_JOBS = 8
#: The tools that read how a job ended.
JOB_READERS = frozenset({"shell_job_output", "wait_for"})
#: What a read has between how the job stands and what it printed.
NEW_OUTPUT = "── new output ──"
#: Finished jobs kept in the list (and the event) beside the running ones.
MAX_FINISHED_JOBS = 16
#: Output a job keeps in memory that nothing has read yet; older text is only
#: in the job's file, and the next read says so (TD-5499).
JOB_BUFFER_CHARS = 200_000
#: Most text one ``shell_job_output`` call returns; the rest waits for the next.
READ_MAX_CHARS = 20_000
#: The end of each stream a job keeps apart, for a read that leaves text out.
STREAM_END_CHARS = READ_MAX_CHARS // 4
#: Command text kept for the list.
_COMMAND_CHARS = 500
#: How long ``stop`` waits for the job's readers to finish after the kill.
_STOP_GRACE_SECS = 5.0

Kill = Callable[[], Awaitable[str | None]]
Emit = Callable[[list[ShellJobInfo]], Awaitable[None]]
#: Writes the running jobs' processes for the chat, or removes the file on None.
KeepJobs = Callable[[dict[str, Any] | None], Awaitable[None]]


@dataclass
class JobOutput:
    """The job's stdout and stderr, interleaved, with a read cursor.

    Offsets are absolute character counts since the job started, so a read
    after the buffer dropped its oldest text can say how much it missed.
    """

    cap: int = JOB_BUFFER_CHARS
    _text: str = ""
    _start: int = 0
    _cursor: int = 0
    #: Each stream's end, as far as it is unread, and where its last piece starts.
    _streams: dict[str, tuple[str, int]] = field(default_factory=dict)

    @property
    def end(self) -> int:
        return self._start + len(self._text)

    def append(self, text: str, stream: str = "stdout") -> None:
        before, _ = self._streams.get(stream, ("", 0))
        self._streams[stream] = ((before + text)[-STREAM_END_CHARS:], self.end)
        self._text += text
        over = len(self._text) - self.cap
        if over > 0:
            self._text = self._text[over:]
            self._start += over

    @property
    def unread(self) -> int:
        return self.end - max(self._cursor, self._start)

    @property
    def dropped(self) -> int:
        """Characters the buffer let go that nothing has read."""
        return max(0, self._start - self._cursor)

    def ends(self, start: int, end: int) -> tuple[str, int, str]:
        """The unread text's first *start* and last *end* characters, and how
        many are between them. With text dropped, its start is gone, and all
        of the room goes to the end.
        """
        if self.dropped:
            start, end = 0, start + end
        text = self._text[len(self._text) - self.unread :]
        head = text[:start]
        tail = text[len(head) :][-end:] if end else ""
        left = len(text) - len(head) - len(tail)
        if left:  # no part of a secret stays on either side of the gap
            head, tail = keep_start(text, start, ""), keep_end(text, end) if end else ""
        return head, self.dropped + left, tail

    def buried(self, tail: str) -> list[tuple[str, str]]:
        """The streams whose last piece came before *tail*, each with its end."""
        shown_from = self.end - len(tail)
        return [(name, end) for name, (end, at) in self._streams.items() if at < shown_from]

    def last(self, lines: int, chars: int) -> str:
        """The last lines of all it printed, read or not."""
        return "\n".join(keep_end(self._text.rstrip(), chars).splitlines()[-lines:])

    @property
    def held(self) -> str:
        """All that is still held, read or not."""
        return self._text

    def mark_read(self) -> None:
        self._cursor = self.end
        self._streams.clear()

    def read(self, max_chars: int = READ_MAX_CHARS) -> tuple[str, int]:
        """Text since the last read (at most *max_chars*), and chars dropped unread."""
        dropped = self.dropped
        begin = max(self._cursor, self._start) - self._start
        chunk = self._text[begin : begin + max_chars]
        self._cursor = self._start + begin + len(chunk)
        if not self.unread:
            self.mark_read()
        return chunk, dropped


@dataclass
class ShellJob:
    """One background command and what it has printed."""

    job_id: str
    command: str
    kill: Kill
    started_at: float = field(default_factory=time.time)
    status: ShellJobStatus = "running"
    exit_code: int | None = None
    ended_at: float | None = None
    output: JobOutput = field(default_factory=JobOutput)
    full: FullOutput | None = None
    #: How the checks of its command ended, a line for each that its exit code does not
    #: say, once it has ended (:mod:`tstd.shell_watch`).
    said: str = ""
    watcher: asyncio.Task[None] | None = None
    #: The call that started it, as the undo knows it (``tools.covered``).
    call_id: str = ""
    #: The number of its process, and that process as a start after a crash finds it.
    pid: int | None = None
    process: LeftProcess | None = None
    #: Its container, in an unattended run (``autonomy/containers.py``), for the same start.
    container: dict[str, str] | None = None
    #: It outlived its command's time, or the agent waited for it: it is to end by itself.
    expected: bool = False
    #: The turn is over, and the chat goes on once this ends (:meth:`ShellJobs.leave`).
    awaited: bool = False
    #: It ended by itself, or was lost, and the agent has not been told.
    untold: bool = False
    #: Set once it has ended, however.
    over: asyncio.Event = field(default_factory=asyncio.Event)
    _changed: asyncio.Event = field(default_factory=asyncio.Event)

    async def add(self, text: str, stream: str = "stdout") -> None:
        """Take what the command printed next."""
        self.output.append(text, stream)
        self._changed.set()
        if self.full is not None:
            await self.full.add(text)

    async def wait_for_change(self, timeout: float) -> None:  # noqa: ASYNC109 - a read's bounded wait
        """Return once new output lands or the job ends, or after *timeout*."""
        if self.output.unread or self.status != "running":
            return
        self._changed.clear()
        with contextlib.suppress(TimeoutError):
            await in_time(self._changed.wait(), timeout=timeout)

    def info(self) -> ShellJobInfo:
        return ShellJobInfo(
            job_id=self.job_id,
            command=keep_start(self.command, _COMMAND_CHARS, ""),
            status=self.status,
            exit_code=self.exit_code,
            started_at=self.started_at,
            ended_at=self.ended_at,
            awaited=self.awaited,
        )

    @property
    def how(self) -> str:
        """How it stands, as the first line of a read says it."""
        if self.status == "exited":
            return f"{self.job_id}: exited with code {self.exit_code}"
        return f"{self.job_id}: {self.status}"

    def as_read(self) -> str:
        """What a read of all it printed would show. Nothing counts as read by this."""
        printed = self.output.held or "(none)"
        return "\n".join([self.how, *self.said.splitlines(), NEW_OUTPUT, printed])

    def _end(self, status: ShellJobStatus, exit_code: int | None) -> None:
        self.status = status
        self.exit_code = exit_code
        self.ended_at = time.time()
        self.untold = status in ("exited", "lost")
        self._changed.set()
        self.over.set()


class ShellJobs:
    """The background jobs of one session. The session holds one."""

    def __init__(self, emit: Emit) -> None:
        self._emit = emit
        #: Set by the daemon, for a chat that is kept.
        self.keep: KeepJobs | None = None
        self._kept: dict[str, Any] | None = None
        #: The processes of the helpers' jobs, which no chat of their own keeps.
        self._of_helpers: dict[str, list[dict[str, Any]]] = {}
        self._jobs: dict[str, ShellJob] = {}
        self._next = 1
        self._closed = False
        #: Those that ran before the turn began.
        self._from_before: frozenset[str] = frozenset()

    def get(self, job_id: str) -> ShellJob | None:
        return self._jobs.get(job_id)

    def list(self) -> list[ShellJob]:
        return list(self._jobs.values())

    def runs_for(self, call_id: str) -> bool:
        """Whether something that the call *call_id* started still runs."""
        return any(j.call_id == call_id and j.status == "running" for j in self._jobs.values())

    @property
    def running(self) -> int:
        return sum(1 for job in self._jobs.values() if job.status == "running")

    @property
    def closed(self) -> bool:
        """The session has ended: no command may stay behind."""
        return self._closed

    def untold(self) -> Sequence[ShellJob]:
        """The jobs that ended and that the agent has not been told of, oldest first."""
        return [job for job in self._jobs.values() if job.untold]

    def refusal(self) -> str | None:
        """Why the agent cannot start one more now, or None. A command that only outlived
        its time is never refused: it runs already."""
        if self._closed:
            return "this session has ended; it cannot start a background job"
        if self.running >= MAX_RUNNING_JOBS:
            return (
                f"this session already runs {MAX_RUNNING_JOBS} background jobs; "
                "stop one with shell_job_stop first"
            )
        return None

    def new_job(
        self, command: str, kill: Kill, call_id: str = "", pid: int | None = None
    ) -> ShellJob:
        """A job, numbered in this session's order. ``add`` lists it."""
        job = ShellJob(f"job-{self._next}", command, kill, call_id=call_id, pid=pid)
        self._next += 1
        return job

    async def add(self, job: ShellJob) -> None:
        self._jobs[job.job_id] = job
        self._prune()
        if self.keep is not None and job.pid is not None:
            job.process = await asyncio.to_thread(LeftProcess.of, job.pid)
        await self._changed()

    async def finished(self, job: ShellJob, exit_code: int | None) -> None:
        """The watcher saw the command end by itself."""
        if job.status != "running":
            return
        job._end("exited", exit_code)
        await self._changed()

    async def stop(self, job: ShellJob, status: ShellJobStatus = "stopped") -> str | None:
        """Kill the job's process group. Returns the kill's note, if any."""
        if job.status != "running":
            return None
        job._end(status, None)
        note = await job.kill()
        watcher = job.watcher
        if watcher is not None and not watcher.done():
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await in_time(asyncio.shield(watcher), timeout=_STOP_GRACE_SECS)
            if not watcher.done():
                watcher.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watcher
        await self._changed()
        return note

    async def begin_turn(self) -> None:
        """A turn begins: what runs now is not that turn's, and the chat waits no more."""
        self._from_before = frozenset(j.job_id for j in self.list() if j.status == "running")
        await self.let_go()

    async def let_go(self) -> None:
        """The chat waits for none of them any more: the end of one starts no turn."""
        for job in self.list():
            job.awaited = False
        await self._save()

    @property
    def chat_waits(self) -> bool:
        """Whether the chat goes on by itself after a command, with no turn open: it runs, or
        it has ended and its turn is about to begin."""
        return any(j.awaited and (j.status == "running" or j.untold) for j in self.list())

    def waited_for(self, named: str) -> Sequence[ShellJob]:
        """The commands among what *named* says the chat waits for: those it names, else
        those that are to end by themselves. The end of one starts a turn."""
        running = [job for job in self.list() if job.status == "running"]
        by_name = [j for j in running if re.search(rf"\b{re.escape(j.job_id)}\b", named)]
        return by_name or [job for job in running if job.expected]

    async def leave(self, jobs: Sequence[ShellJob]) -> None:
        """The turn ends, and the chat waits for *jobs*."""
        for job in jobs:
            job.awaited = True
        await self._changed()

    async def stop_running(
        self, *, of_turn: bool = False, status: ShellJobStatus = "stopped"
    ) -> None:
        """Kill what still runs; new jobs may start. *of_turn*: only what began in this turn."""
        for job in self.list():
            if job.status == "running" and not (of_turn and job.job_id in self._from_before):
                await self.stop(job, status)

    async def stop_all(self, status: ShellJobStatus = "stopped") -> None:
        """The session ended: kill every running job and take no new ones. ``lost`` when TST
        Desk stops, and the chat goes on later without them."""
        self._closed = True
        await self.stop_running(status=status)

    def keep_for(self, helper: str) -> KeepJobs | None:
        """What keeps the jobs of *helper*, beside this chat's own."""
        if self.keep is None:
            return None

        async def keep(row: dict[str, Any] | None) -> None:
            self._of_helpers.pop(helper, None)
            if row is not None:
                self._of_helpers[helper] = row["jobs"]
            await self._save()

        return keep

    async def restore(self, events: Sequence[DaemonEvent], left: object = None) -> bool:
        """After a restart: the old daemon's jobs, those that ran then as ``lost``. Returns
        whether the chat was to go on after one of them.

        They belonged to a process that is gone, so this daemon can neither read nor stop
        them. A new job gets a number of its own, and the agent is told of those that it
        still takes for running. *left* is what was kept (:meth:`_save`): the processes there
        are those of a crash. They are ended, so that nothing holds a port that nobody uses.
        """
        waited = isinstance(left, dict) and left.get("waits") is True
        if left is not None:
            await asyncio.to_thread(end_left, left)
            if self.keep is not None:
                with contextlib.suppress(OSError):
                    await self.keep(None)
        newest = _newest(events)
        if newest is None:
            return waited
        lost = lost_jobs_after_restart(events)
        for info in lost or newest.jobs:
            job = ShellJob(info.job_id, info.command, _nothing_to_kill, started_at=info.started_at)
            job.status, job.exit_code = info.status, info.exit_code
            job.ended_at, job.awaited = info.ended_at, waited and info.awaited
            job.over.set()
            self._jobs[job.job_id] = job
        for job_id in _untold(events, {info.job_id for info in lost or newest.jobs}):
            self._jobs[job_id].untold = True
        self._next = 1 + max((_number(job_id) for job_id in _known(events)), default=0)
        if lost is not None:
            await self._changed()
        return waited

    def _prune(self) -> None:
        finished = [j for j in self._jobs.values() if j.status != "running"]
        for job in finished[: max(0, len(finished) - MAX_FINISHED_JOBS)]:
            del self._jobs[job.job_id]

    async def _changed(self) -> None:
        self._prune()
        await self._save()
        await self._emit([job.info() for job in self._jobs.values()])

    async def _save(self) -> None:
        """Keep which processes run, so that a start after a crash can end them, and whether
        the chat waits for one, so that a start goes on with it."""
        running = [j for j in self._jobs.values() if j.status == "running" and j.process]
        rows = [
            {"job_id": j.job_id, **j.process.row(), "container": j.container}
            for j in running
            if j.process
        ]
        rows += [one for jobs in self._of_helpers.values() for one in jobs]
        waits = self.chat_waits
        row = {"jobs": rows, "waits": waits} if rows or waits else None
        if self.keep is None or row == self._kept:
            return
        try:
            await self.keep(row)
            self._kept = row
        except OSError as e:
            log.warning("background jobs not kept", extra={"extra_fields": {"error": str(e)}})


async def _nothing_to_kill() -> None:
    """The job was another daemon's."""


def _newest(events: Sequence[DaemonEvent]) -> ShellJobsEvent | None:
    return next((e for e in reversed(events) if isinstance(e, ShellJobsEvent)), None)


def _known(events: Sequence[DaemonEvent]) -> set[str]:
    """Every job the log knows, also those that its newest list has let go."""
    return {job.job_id for e in events if isinstance(e, ShellJobsEvent) for job in e.jobs}


def _number(job_id: str) -> int:
    digits = job_id.rpartition("-")[2]
    return int(digits) if digits.isdigit() else 0


def _untold(events: Sequence[DaemonEvent], listed: Collection[str]) -> list[str]:
    """Those of *listed* that ran the last time the agent said something: it does not know
    that they are over. One that it stopped itself, or that Stop ended, it knows."""
    said = next((e.seq for e in reversed(events) if isinstance(e, AssistantModel)), 0)
    before = _newest([e for e in events if e.seq < said])
    ran = {job.job_id for job in before.jobs if job.status == "running"} if before else set()
    since = [e for e in events if isinstance(e, ShellJobsEvent) and e.seq > said]
    ran |= {job.job_id for e in since for job in e.jobs if job.status == "running"}
    newest = _newest(events)
    states = {job.job_id: job.status for job in newest.jobs} if newest is not None else {}
    return [j for j in states if j in listed and j in ran and states[j] != "stopped"]


def lost_jobs_after_restart(events: Sequence[DaemonEvent]) -> list[ShellJobInfo] | None:
    """On revive: the newest list with every ``running`` job marked ``lost``.

    None when nothing was running. A revived session has a new daemon, and
    the old daemon's jobs are not this one's to read or stop.
    """
    newest = _newest(events)
    if newest is None or not any(j.status == "running" for j in newest.jobs):
        return None
    return [
        j.model_copy(update={"status": "lost"}) if j.status == "running" else j for j in newest.jobs
    ]
