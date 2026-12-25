"""What the last ending named stays until it is settled (TD-5521).

A job that ended with "Needs you" or "Done, not checked" named what was left: a
check that had not passed, a step that was blocked or still open. The person
writes "continue", and the turn after it starts from there: the checks count as
checks that have not passed since, and the steps are the list's own. Each is
named again by every ending until the check passes, or the step is done or
dropped.

It is over when a new goal is written, because then it is another job. Two
kinds of goal are the same job going on. A model may write its goal anew after a
bare "continue". And the app's goal lasts for one job (TD-5524), so the turn
after it always gets a new one; when the person wrote too little to say what to
do, that goal is the last one with their words after it.

All of it is read from the log, so it survives a restart and follows the branch.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .app_goal import says_a_job, says_what_to_do, words_of
from .branch_log import branch_events, jobs
from .check_commands import CheckLine, CheckName, read_line
from .job_checks import HIDDEN, JobChecks, LeftCheck
from .protocol import DaemonEvent, StopCheck, TodoLoop, ToolCall, TurnComplete, TurnNeed
from .protocol import ToolResult as ToolResultEvent
from .tools.results import ToolResult
from .turn_outcome import NEED_TEXT_CHARS
from .work_checks import shown_command

if TYPE_CHECKING:
    from .session import Session

_Run = tuple[str, Mapping[str, Any], ToolResult]
#: `exited with code 1`, `ran out of time (exit code 124)`.
_CODE = re.compile(r"\bcode (-?\d+)\b")


class LastEnding:
    """How the last job on the chat's branch ended, and what was logged since."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._root = Path(session.workspace_path) if session.workspace_path else None
        *ended, self._since = jobs(branch_events(session.event_log.all_events))
        self._before = [event for job in ended for event in job]
        last = self._before[-1] if self._before else None
        self.needs = last.needs if isinstance(last, TurnComplete) else []

    @property
    def named_steps(self) -> bool:
        """Whether it named steps of the list, blocked or open."""
        return any(need.kind in ("blocked", "open") for need in self.needs)

    def over(self) -> bool:
        """Whether a goal written since then began another job."""
        goals = [e for e in self._before if isinstance(e, TodoLoop) and e.goal is not None]
        by_app = goals[-1].by_app if goals else False
        for at, event in enumerate(self._since):
            if not isinstance(event, TodoLoop) or event.goal is None:
                continue
            words = words_of(self._since[:at])
            changed = event.kind == "goal_changed" and not by_app
            if any(map(says_what_to_do, words)) if changed else says_a_job(words):
                return True
            by_app = event.by_app
        return False

    def checks(self) -> list[LeftCheck]:
        """The checks it named that have not passed since."""
        named = self._named_checks()
        if not named:
            return []
        work = JobChecks(self._session)
        before = _runs(self._before)
        work.track(before[_first_of_last_runs(before, named) :], self._root)
        # One line can leave two: `npm run lint; npm test` hides how the first ended.
        known = {(check.command, check.reason): check for check in work.left}
        left = [known.get((need.text, need.reason or "")) or self._unseen(need) for need in named]
        for check, need in zip(left, named, strict=True):
            check.unsettled = need.kind == "unsettled"
        names = frozenset().union(*(check.left for check in left))
        # What ran in a turn without an ending: a pass settles, nothing is added.
        work.left = left
        work.track(_runs(self._since), self._root)
        left = [check for check in work.left if check.left & names]
        for check in left:
            check.carried = True
        return left

    def _named_checks(self) -> list[TurnNeed]:
        """The commands it named. The done-check's items are left out: the
        done-check runs again at the end of every turn."""
        items = {
            item.item[:NEED_TEXT_CHARS]
            for event in self._before
            if isinstance(event, StopCheck)
            for item in event.items
        }
        return [
            need
            for need in self.needs
            if need.kind in ("check", "unsettled") and need.text not in items
        ]

    def _unseen(self, need: TurnNeed) -> LeftCheck:
        """A check whose runs the log no longer has, known by its command."""
        line = read_line(need.text, self._root) or CheckLine({0: (need.text,)})
        reason = need.reason or ""
        fell_short = _fell_short(line, reason)
        return LeftCheck(
            need.text,
            reason,
            fell_short,
            fell_short,
            failed=reason.startswith("exited with"),
            edited=True,
            plain=line.plain,
        )


def _fell_short(line: CheckLine, reason: str) -> frozenset[CheckName]:
    """The checks of *line* that *reason* speaks of; all of them if it is unclear."""
    if reason == HIDDEN:
        return line.read(0).hidden or line.names
    code = _CODE.search(reason)
    found = line.read(int(code.group(1)) if code is not None else None)
    return found.failed or found.unended or line.names


def _runs(events: Sequence[DaemonEvent]) -> list[_Run]:
    """The tool calls that ran to a result, in the order the results came."""
    calls = {e.tool_call_id: e for e in events if isinstance(e, ToolCall)}
    return [
        (
            calls[e.tool_call_id].name,
            calls[e.tool_call_id].arguments,
            ToolResult(
                tool_call_id=e.tool_call_id,
                name=calls[e.tool_call_id].name,
                status=e.status,
                output=e.output,
                error_code=e.error_code,
            ),
        )
        for e in events
        if isinstance(e, ToolResultEvent) and e.tool_call_id in calls
    ]


def _first_of_last_runs(runs: Sequence[_Run], named: Sequence[TurnNeed]) -> int:
    """Where to start reading: from there on every named command has its last run."""
    last = {
        shown_command(str(arguments.get("command") or "")): at
        for at, (name, arguments, _) in enumerate(runs)
        if name == "shell"
    }
    return min((last[need.text] for need in named if need.text in last), default=len(runs))
