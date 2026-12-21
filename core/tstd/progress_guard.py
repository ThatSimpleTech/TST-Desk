"""Warn a turn that goes round in circles, and let it carry on.

One check: the same tool batch (same tools, same arguments) with the same
results ``IDENTICAL_ROUNDS`` times in a row. The model then gets a note:
it has made the same call that many times and got the same result, so
change approach. The turn goes on. A successful ``fs_write`` or
``fs_edit``, any different batch, or a result that changed clears the
streak (TD-5504). So does a batch that polls a background job or worker
still running: a quiet build answers every poll the same, and waiting for
it is not a loop.

A turn nobody can resume (a ``tst run --on-ask deny-and-continue`` turn or
a scheduled job's turn) is never paused for this: it is warned again
after every ``REPEATS_AFTER_WARNING`` more identical batches, and its own
time and budget limits still end it. A turn a person can resume pauses
only as a last resort, when the model makes the same call
``REPEATS_AFTER_WARNING`` more times after the warning; Resume clears the
streak and the same turn continues.

That is all it checks. A long turn with varied calls is never
interrupted: no tool-free progress question, and no ceiling on calls
without a write. What keeps a long turn on track is the todo loop
(TD-5459), which works from the model's own list and review rounds.

Autonomy runs have their own circuit breakers (TD-4203) and this guard
does not run for them. A delegate child does not run it either. Skip-all
(TD-806) and plan mode change nothing here: a loop is a loop either way.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from .full_output import without_names
from .todo_loop import NOTE_PREFIX

if TYPE_CHECKING:
    from .session import Session

GuardGate = Literal["proceed", "warn", "pause"]

# A file write is the sign that the turn changed the workspace.
# Shell output is not: the stuck sessions were successful shell calls.
PROGRESS_WRITE_TOOLS = frozenset({"fs_write", "fs_edit"})

IDENTICAL_ROUNDS = 4

#: Identical batches after a warning before the next step: a pause when a
#: person can resume, another warning when nobody can. The same count as
#: the first warning, so the model gets as many tries after it as before.
REPEATS_AFTER_WARNING = 4


class ToolNote(NamedTuple):
    """What the guard keeps of one dispatched call."""

    name: str
    #: The arguments as canonical JSON.
    arguments: str
    #: It wrote a file.
    wrote: bool
    #: A digest of its status and output.
    result: str
    #: It read a background job or worker that is still running.
    waiting: bool = False


def tool_note(
    name: str,
    arguments: Mapping[str, Any],
    *,
    status: str,
    output: str = "",
    waiting: bool = False,
) -> ToolNote:
    """One dispatched call as the guard compares it."""
    canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str)
    wrote = status == "success" and name in PROGRESS_WRITE_TOOLS
    result = hashlib.sha256(f"{status}\0{without_names(output)}".encode()).hexdigest()
    return ToolNote(name, canonical, wrote, result, waiting)


def polls_running(session: Session, name: str, arguments: Mapping[str, Any]) -> bool:
    """Whether the call read a job or worker of *session* that is still running (TD-5504).

    With no id the call lists them all, and one still running is enough.
    """
    if name == "shell_job_output":
        jobs = session.shell_jobs.list()
        wanted = arguments.get("job_id")
        return any(j.status == "running" for j in jobs if wanted is None or j.job_id == wanted)
    if name == "delegate_output":
        wanted = arguments.get("worker_id")
        return any(w.live for w in session.workers.all() if wanted is None or w.id == wanted)
    return False


def warning_text(names: Sequence[str], count: int) -> str:
    """The note the model reads when it repeats the same call."""
    unique = list(dict.fromkeys(names))
    call = f"call to {unique[0]}" if len(unique) == 1 else f"calls ({', '.join(unique)})"
    return (
        f"{NOTE_PREFIX} You have made the same {call} {count} times in a row with the same "
        "arguments, and got the same result each time. Change approach: read the result you "
        "have, try something different, or move on to the next open todo item."
    )


@dataclass
class ProgressGuard:
    """The identical-batch streak. One instance per user message."""

    last_batch: tuple[ToolNote, ...] | None = None
    identical_streak: int = 0
    #: The streak when the model was last warned; 0 when it has not been.
    warned_at: int = 0
    pause_reason: str = ""
    warning: str = ""

    def note_tools(self, calls: Sequence[ToolNote]) -> None:
        """Record one dispatched batch. A write, or waiting on a job, clears the streak."""
        if not calls:
            return
        if any(call.wrote or call.waiting for call in calls):
            self._clear()
            return
        batch = tuple(calls)
        if batch == self.last_batch:
            self.identical_streak += 1
        else:
            self.identical_streak = 1
            self.warned_at = 0
        self.last_batch = batch

    def on_resume(self) -> None:
        """The user let the same turn continue. Start the streak over."""
        self._clear()
        self.pause_reason = ""

    def before_model_call(self, *, unattended: bool = False) -> GuardGate:
        """Warn at ``IDENTICAL_ROUNDS`` identical batches; else proceed.

        After a warning, ``REPEATS_AFTER_WARNING`` more pause a turn a
        person can resume, and warn again in one nobody can (*unattended*).
        """
        streak = self.identical_streak
        if self.warned_at == 0:
            due = streak >= IDENTICAL_ROUNDS
        else:
            due = streak - self.warned_at >= REPEATS_AFTER_WARNING
        if not due:
            return "proceed"
        if self.warned_at and not unattended:
            self.pause_reason = f"progress guard: the same tool call repeated {streak} times"
            return "pause"
        self.warned_at = streak
        self.warning = warning_text([call.name for call in self.last_batch or ()], streak)
        return "warn"

    def _clear(self) -> None:
        self.last_batch = None
        self.identical_streak = 0
        self.warned_at = 0
