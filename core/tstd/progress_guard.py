"""Warn a turn that goes round in circles, and let it carry on.

One check: the same tool batch (same tools, same arguments)
``IDENTICAL_ROUNDS`` times in a row. The model then gets a note: it has
made the same call that many times (and got the same result, when it
did), so change approach. The turn goes on. A successful ``fs_write`` or
``fs_edit``, or any different batch, clears the streak.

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
from typing import Any, Literal

from .todo_loop import NOTE_PREFIX

GuardGate = Literal["proceed", "warn", "pause"]

# A file write is the sign that the turn changed the workspace.
# Shell output is not: the stuck sessions were successful shell calls.
PROGRESS_WRITE_TOOLS = frozenset({"fs_write", "fs_edit"})

IDENTICAL_ROUNDS = 4

#: Identical batches after a warning before the next step: a pause when a
#: person can resume, another warning when nobody can. The same count as
#: the first warning, so the model gets as many tries after it as before.
REPEATS_AFTER_WARNING = 4

#: One dispatched call: name, canonical arguments, whether it wrote a file,
#: and a digest of its result.
ToolNote = tuple[str, str, bool, str]


def tool_note(
    name: str, arguments: Mapping[str, Any], *, status: str, output: str = ""
) -> ToolNote:
    """One dispatched call: name, canonical args, whether it wrote a file, its result."""
    canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str)
    wrote = status == "success" and name in PROGRESS_WRITE_TOOLS
    result = hashlib.sha256(f"{status}\0{output}".encode()).hexdigest()
    return (name, canonical, wrote, result)


def warning_text(names: Sequence[str], count: int, *, same_result: bool) -> str:
    """The note the model reads when it repeats the same call."""
    unique = list(dict.fromkeys(names))
    call = f"call to {unique[0]}" if len(unique) == 1 else f"calls ({', '.join(unique)})"
    result = ", and got the same result each time" if same_result else ""
    return (
        f"{NOTE_PREFIX} You have made the same {call} {count} times in a row with the same "
        f"arguments{result}. Change approach: read the result you have, try something "
        "different, or move on to the next open todo item."
    )


@dataclass
class ProgressGuard:
    """The identical-batch streak. One instance per user message."""

    last_fingerprint: tuple[tuple[str, str], ...] | None = None
    last_results: tuple[str, ...] | None = None
    identical_streak: int = 0
    same_results: bool = True
    #: The streak when the model was last warned; 0 when it has not been.
    warned_at: int = 0
    pause_reason: str = ""
    warning: str = ""

    def note_tools(self, calls: Sequence[ToolNote]) -> None:
        """Record one dispatched batch. A successful write clears the streak."""
        if not calls:
            return
        if any(wrote for _name, _args, wrote, _result in calls):
            self._clear()
            return
        fingerprint = tuple((name, args) for name, args, _wrote, _result in calls)
        results = tuple(result for _name, _args, _wrote, result in calls)
        if fingerprint == self.last_fingerprint:
            self.identical_streak += 1
            self.same_results = self.same_results and results == self.last_results
        else:
            self.identical_streak = 1
            self.same_results = True
            self.warned_at = 0
        self.last_fingerprint = fingerprint
        self.last_results = results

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
        names = [name for name, _args in self.last_fingerprint or ()]
        self.warning = warning_text(names, streak, same_result=self.same_results)
        return "warn"

    def _clear(self) -> None:
        self.last_fingerprint = None
        self.last_results = None
        self.identical_streak = 0
        self.same_results = True
        self.warned_at = 0
