"""The commands of a chat that failed and have not passed since (TD-5597).

When a chat is shortened, or a long turn's older steps are folded into a note, the calls
that failed can be among what goes. A summary says in a model's words what is unfinished, and
an extract keeps 200 characters of a result. So the app writes the failed commands into both
itself, from the log and as it reads checks everywhere (:mod:`tstd.job_checks`): the command,
how it ended and the last lines it printed. It goes once the same command passes.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from .check_commands import inline_program
from .job_checks import SHOWN_COMMANDS, JobChecks, LeftCheck, last_lines
from .last_ending import runs_of
from .seen_checks import with_helpers
from .work_checks import shown_command

if TYPE_CHECKING:
    from .protocol import DaemonEvent
    from .session import Session

#: So many of the last lines a command printed go with it.
LINES = 3
_HEAD = (
    "Commands that failed and had not passed again when this was written, newest last. A later "
    "run of one counts more than this:"
)


def failed_commands(
    session: Session, events: Sequence[DaemonEvent] | None = None
) -> list[LeftCheck]:
    """The checks and commands of the chat that failed and have not passed since, oldest
    first. *events* are the log's, with what is about to be added to it."""
    events = session.event_log.all_events if events is None else events
    root = Path(session.workspace_path) if session.workspace_path else None
    runs = runs_of(with_helpers(events))
    work = JobChecks(session)
    work.track(runs, root)
    work.track([], root)  # what has ended since in the background
    work.set_gone_aside()
    ran = {_key(str(arguments.get("command") or "")) for _, arguments, _ in runs}
    # What the job that runs knows of a run that the log no longer has.
    loop = session.todo_loop
    before = [check for check in loop.work.left if _key(check.line) not in ran] if loop else []
    return [check for check in (*before, *work.left) if _still_fails(check)]


def _key(command: str) -> str:
    return " ".join(command.split())


def _still_fails(check: LeftCheck) -> bool:
    """Whether running it again is how to find out: a script typed for the moment is not run
    again, and one whose file is gone cannot be."""
    return check.failed and not check.gone and any(inline_program(n) is None for n in check.left)


def failed_commands_text(session: Session, events: Sequence[DaemonEvent] | None = None) -> str:
    """:func:`failed_commands` for a summary or a fold's note; empty when there are none."""
    failed = failed_commands(session, events)
    if not failed:
        return ""
    lines = [_HEAD]
    for at, check in enumerate(failed, start=1):
        lines.append(f"- `{check.command}`: {check.reason}")
        if at > len(failed) - SHOWN_COMMANDS:
            printed = last_lines(check.output).splitlines()[-LINES:]
            lines += [f"  | {shown_command(line)}" for line in printed]
    return "\n".join(lines)
