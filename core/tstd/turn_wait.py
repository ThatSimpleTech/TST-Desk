"""What a turn waits for, and what wakes the agent (TD-5602).

``wait_for`` keeps the turn open, with no model call, until a background command ends, a
file is there (:mod:`tstd.file_wait`), a time comes, the person writes or presses **Go on
now**, or Stop. ``turn.json`` keeps it, so a restart goes on waiting until the same time and
for the same file; a command does not outlive the restart, and the agent reads that at once.

A command that ends by itself while nobody waits for it is told too: a turn that runs reads
it before its next model call (:func:`inject_job_notes`), and a chat whose turn is over
starts one (:func:`job_ended`). Not in a chat where the person pressed Stop, or whose turn
failed: there it waits for the next message. A command that the agent or Stop ended is no
news to anybody.

A run that nobody watches leaves no command behind (:func:`stop_with_the_turn`).
"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .protocol import TurnComplete, TurnWait, TurnWaitsFor
from .provider import ChatMessage

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .file_wait import FileWait
    from .session import Session
    from .shell_jobs import ShellJob

#: What ends a wait. ``stop``: the turn was stopped, or the chat ended.
WokenBy = Literal["job", "file", "time", "message", "go_on", "stop"]

#: How the app's note about commands begins; no person wrote such a message.
NOTE_PREFIX = "[TST Desk: background command]"
#: What the message of a turn that the app starts stands for: go on with the work there is.
GO_ON = "Go on."
#: How much of a command's end the note has. The rest is one call away.
LAST_LINES = 20
_LAST_CHARS = 2_000
_COMMAND_CHARS = 200
_SHOWN_CHARS = 80
_FILE_CHARS = 500

LOST = "TST Desk was restarted while it ran, which ended it. Start it again if you still need it."


@dataclass
class AgentWait:
    """One call of ``wait_for`` that waits now."""

    tool_call_id: str
    why: str
    job: ShellJob | None
    #: Unix seconds, None without a time.
    until: float | None
    #: When it began, also before a restart.
    began: float = field(default_factory=time.time)
    file: FileWait | None = None
    go_on: asyncio.Event = field(default_factory=asyncio.Event)

    def shown(self) -> TurnWaitsFor:
        """It as the window shows it."""
        job = self.job
        return TurnWaitsFor(
            job_id=job.job_id if job is not None else None,
            command=job.command[:_COMMAND_CHARS] if job is not None else None,
            file=self.file.name[-_FILE_CHARS:] if self.file is not None else None,
            until=self.until,
            why=self.why,
        )

    def row(self) -> dict[str, Any]:
        """It as ``turn.json`` keeps it."""
        job_id = self.job.job_id if self.job is not None else None
        said = {"job_id": job_id, "until": self.until, "began": self.began, "why": self.why}
        file = self.file.row() if self.file is not None else {}
        return {"call": self.tool_call_id, **said, **file}


def kept_wait(session: Session, tool_call_id: str) -> dict[str, Any] | None:
    """How this call waited before a restart (:meth:`AgentWait.row`), if it did."""
    place = session.turn_place
    kept = place.file.wait_for if place is not None else None
    return kept if kept and kept.get("call") == tool_call_id else None


def kept_times(kept: dict[str, Any] | None) -> tuple[float, float | None] | None:
    """When a *kept* wait began, and until when."""
    began, until = (kept.get("began"), kept.get("until")) if kept else (None, None)
    if not isinstance(began, int | float):
        return None
    return float(began), float(until) if isinstance(until, int | float) else None


async def wait(session: Session, waiting: AgentWait) -> WokenBy:
    """Until something wakes the turn. Returns what did."""
    from .server_wait import _until as until

    place, began = session.turn_place, time.time()
    job, file = waiting.job, waiting.file
    if job is not None:
        job.expected = True
    # A message that waits behind the turn is read now, not once the wait is over.
    session.let_waiting_in()
    if not session.message_waits:
        session.steer_arrived.clear()
    session.agent_wait = waiting
    watch = asyncio.create_task(file.watch()) if file is not None else None
    try:
        if place is not None:
            place.file.wait_for = waiting.row()
            await place.keep_now()
        await _say(session, waiting.shown())
        early = [session.steer_arrived, waiting.go_on]
        early += [job.over] if job is not None else []
        early += [file.came] if file is not None else []
        async with session.while_it_waits():
            while (by := _woken(session, waiting)) is None:
                await until(session, waiting.until or math.inf, early)
                if not session.message_waits:
                    session.steer_arrived.clear()
    finally:
        if watch is not None:
            watch.cancel()
        session.agent_wait = None
        session.waited_secs += time.time() - began
    if session.cancel_requested:
        return by  # a restart goes on waiting
    if place is not None:
        place.file.wait_for = None
        await place.keep_now()
    await _say(session, None, by)
    return by


def _woken(session: Session, waiting: AgentWait) -> WokenBy | None:
    if session.cancel_requested or session.stop_turn_requested:
        return "stop"
    if waiting.job is not None and waiting.job.over.is_set():
        return "job"
    if waiting.file is not None and waiting.file.came.is_set():
        return "file"
    if session.message_waits:
        return "message"
    if waiting.go_on.is_set():
        return "go_on"
    if waiting.until is not None and time.time() >= waiting.until:
        return "time"
    return None


async def _say(session: Session, waits: TurnWaitsFor | None, by: WokenBy | None = None) -> None:
    await session.event_log.add(TurnWait(session_id=session.id, waiting=waits, woken_by=by, seq=1))


# ── A command that ended ─────────────────────────────────────────────────


def _command(job: ShellJob, limit: int) -> str:
    command = " ".join(job.command.split())
    return command if len(command) <= limit else f"{command[: limit - 1]}…"


def _ended_line(job: ShellJob) -> str:
    """How *job* ended, for the agent."""
    how = f"exited with code {job.exit_code}" if job.status == "exited" else job.status
    return f"{job.job_id}: {how} ({_command(job, _COMMAND_CHARS)})"


def for_person(jobs: Sequence[ShellJob]) -> str:
    """The same for the person, in one sentence that the chat shows."""
    job, more = jobs[0], len(jobs) - 1
    how = "was ended by the restart" if job.status == "lost" else "has ended"
    if job.exit_code:
        how += f" with exit code {job.exit_code}"
    others = f", and {more} more" if more else ""
    return f"{_command(job, _SHOWN_CHARS)} {how}{others}."


def _note(jobs: Sequence[ShellJob]) -> str:
    """What the agent is told of *jobs*, which it is told of with this. The first line has
    the sentence for the person (:func:`line_of`)."""
    parts = [f"{NOTE_PREFIX} {for_person(jobs)}", "The user did not write this."]
    for job in jobs:
        job.untold = False
        parts.append(_ended_line(job))
        if job.status == "lost":
            parts.append(LOST)
            continue
        parts += job.said.splitlines()
        if end := job.output.last(LAST_LINES, _LAST_CHARS):
            parts += ["── its last lines ──", end]
        parts.append(f"shell_job_output job_id={job.job_id} shows what you have not read.")
    return "\n".join(parts)


def is_job_note(text: str) -> bool:
    """True for a note about background commands: a user message that no person wrote."""
    return text.startswith(NOTE_PREFIX)


def line_of(note: str) -> str:
    """The sentence for the person in a note about background commands."""
    return note.removeprefix(NOTE_PREFIX).partition("\n")[0].strip()


async def inject_job_notes(session: Session, messages: list[ChatMessage]) -> int:
    """Append a note for the commands that ended and the agent has not heard about."""
    jobs = session.shell_jobs.untold()
    if not jobs:
        return 0
    messages.append(ChatMessage(role="user", content=_note(jobs), steer=True))
    await session.conversation_changed()
    await _say(session, None, "job")
    return len(jobs)


async def job_ended(session: Session, job: ShellJob) -> None:
    """*job* ended by itself. A chat whose turn is over starts one; else the turn is told."""
    if job.untold:
        await wake(session)


async def wake(session: Session) -> bool:
    """Start a turn for the commands that ended after the last one, if one may start."""
    jobs = session.shell_jobs.untold()
    # What a restart took away is news at once only to a chat that waited for it.
    if not any(job.status == "exited" or job.awaited for job in jobs):
        return False
    from .local_time import sent_now
    from .session import QueuedUserMessage

    sent = await asyncio.to_thread(sent_now, session.person_zone)
    here = await asyncio.to_thread(Path(session.workspace_path).is_dir)
    if not here or not _may_wake(session):  # or the person was quicker: their turn reads it
        if not (session.turn_in_flight or session.cancel_requested):  # a quit: woken later
            await session.shell_jobs.let_go()
        return False
    jobs = session.shell_jobs.untold()
    if not jobs:
        return False
    # No await from here until the message counts: the chat is at work all the while.
    note = (
        f"{_note(jobs)}\n"
        "Go on with the work that waited for this. When nothing did, tell the user in one "
        "sentence what it means for them."
    )
    await session.add_user_message(
        QueuedUserMessage(display=line_of(note), provider=note, from_app=True, sent=sent)
    )
    return True


def _may_wake(session: Session) -> bool:
    """Whether the app may start a turn by itself: none runs, and the last one ended as the
    agent wanted. After Stop, a failure or a cap the next step is the person's."""
    if session.delegate_depth > 0 or session.autonomy or session.cancel_requested:
        return False
    if session.takes_no_more:
        return False
    if ends_with_the_turn(session):
        return False
    if session.turn_in_flight or session.state not in ("idle", "running"):
        return False
    events = session.event_log.all_events
    last = next((e for e in reversed(events) if isinstance(e, TurnComplete)), None)
    return last is not None and not last.failed and last.error_code is None


# ── The end of a run that nobody watches ─────────────────────────────────


def ends_with_the_turn(session: Session) -> bool:
    """Whether nobody stays with the chat after this turn: a scheduled run, ``tst run``. What
    the turn left running is stopped then. An unattended run has more turns, and stops it
    at its own end."""
    from .tools.ask_user import denies_every_ask

    if session.autonomy:
        return False
    # ``reports_to``: also a scheduled run that waited for a yes and goes on after it.
    scheduled = session.report_sent_on or session.reports_to is not None
    return scheduled or denies_every_ask(session)


async def stop_with_the_turn(session: Session) -> None:
    """The turn ends: stop the commands it began, where nobody stays."""
    if ends_with_the_turn(session):
        await session.shell_jobs.stop_running(of_turn=True)


__all__ = [
    "GO_ON",
    "LAST_LINES",
    "LOST",
    "NOTE_PREFIX",
    "AgentWait",
    "WokenBy",
    "ends_with_the_turn",
    "for_person",
    "inject_job_notes",
    "is_job_note",
    "job_ended",
    "kept_times",
    "kept_wait",
    "line_of",
    "stop_with_the_turn",
    "wait",
    "wake",
]
