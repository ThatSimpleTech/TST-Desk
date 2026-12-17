"""Pause an interactive turn that goes round in circles.

One stop: the same tool batch (same tools, same arguments)
``IDENTICAL_ROUNDS`` times in a row pauses the turn for the user. A
successful ``fs_write`` or ``fs_edit`` clears the streak, and so does
Resume; the same turn then continues.

That is all it checks. A long turn with varied calls is never
interrupted: no tool-free progress question, and no ceiling on calls
without a write. What keeps a long turn on track is the todo loop
(TD-5459), which works from the model's own list and review rounds.

Autonomy runs have their own circuit breakers (TD-4203) and this guard
does not run for them. A delegate child does not run it either: the child
is not a session the user can resume. The pause is the same under
skip-all (TD-806) and plan mode: a loop is a loop either way.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

GuardGate = Literal["proceed", "pause"]

# A file write is the sign that the turn changed the workspace.
# Shell output is not: the stuck sessions were successful shell calls.
PROGRESS_WRITE_TOOLS = frozenset({"fs_write", "fs_edit"})

IDENTICAL_ROUNDS = 4

ToolNote = tuple[str, str, bool]


def tool_note(name: str, arguments: Mapping[str, Any], *, status: str) -> ToolNote:
    """One dispatched call: name, canonical args, and whether it wrote a file."""
    canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str)
    wrote = status == "success" and name in PROGRESS_WRITE_TOOLS
    return (name, canonical, wrote)


@dataclass
class ProgressGuard:
    """The identical-batch streak. One instance per user message."""

    last_fingerprint: tuple[tuple[str, str], ...] | None = None
    identical_streak: int = 0
    pause_reason: str = ""

    def note_tools(self, calls: Sequence[ToolNote]) -> None:
        """Record one dispatched batch. A successful write clears the streak."""
        if not calls:
            return
        if any(wrote for _name, _args, wrote in calls):
            self.last_fingerprint = None
            self.identical_streak = 0
            return
        fingerprint = tuple((name, args) for name, args, _wrote in calls)
        if fingerprint == self.last_fingerprint:
            self.identical_streak += 1
        else:
            self.identical_streak = 1
        self.last_fingerprint = fingerprint

    def on_resume(self) -> None:
        """The user let the same turn continue. Start the streak over."""
        self.last_fingerprint = None
        self.identical_streak = 0
        self.pause_reason = ""

    def before_model_call(self) -> GuardGate:
        """Pause on the same batch ``IDENTICAL_ROUNDS`` times in a row; else proceed."""
        if self.identical_streak >= IDENTICAL_ROUNDS:
            self.pause_reason = (
                f"progress guard: the same tool call repeated {self.identical_streak} times"
            )
            return "pause"
        return "proceed"
