"""What the last ending named stays until it is settled (TD-5521).

A job that ended with "Needs you" or "Done, not checked" named what was left: a
check that had not passed, a step that was blocked or still open.

Such a check counts in the next job, as one that has not passed since, when the
job has to do with it: the person's message says no job by itself ("continue"),
or names the check; or the job works on a step that was open or blocked then,
changes a file that job changed, or runs the check itself
(:class:`~tstd.job_checks.JobChecks`). Otherwise it says nothing of the job. The
ending names it once more, as from before, so that a wrong guess can be seen, and
the one after that no more. A check that can no longer be run
(:mod:`tstd.checks_gone`) is only named, and so is an inline script
(``python3 - <<'PY'``): once mended, it is another one.
Whether a goal was written has no part in it: a model words its goal anew for the
same work, and writes none for other work.

The steps are the list's own. They are named until they are done or dropped, or a
goal is written for another job. Two kinds of goal are the same job going on. A
model may write its goal anew after a bare "continue". And the app's goal lasts
for one job (TD-5524), so the turn after it always gets a new one; when the
person wrote too little to say what to do, that goal is the last one with their
words after it.

All of it is read from the log, so it survives a restart and follows the branch.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .app_goal import says_a_job, says_what_to_do, words_of
from .branch_log import branch_events, jobs
from .check_commands import CheckLine, CheckName, inline_program, read_line
from .checks_gone import checks_gone
from .job_checks import HIDDEN, JobChecks, LeftCheck, helpers_files
from .plain_checks import INTERPRETERS, kinds_of
from .protocol import (
    DaemonEvent,
    StopCheck,
    TaskList,
    TodoLoop,
    ToolCall,
    TurnComplete,
    TurnNeed,
    UserTurn,
)
from .protocol import ToolResult as ToolResultEvent
from .tools.results import ToolResult
from .turn_outcome import NEED_TEXT_CHARS
from .work_checks import changed_files, shown_command, took_effect

if TYPE_CHECKING:
    from .session import Session

_Run = tuple[str, Mapping[str, Any], ToolResult]
#: `exited with code 1`, `ran out of time (exit code 124)`.
_CODE = re.compile(r"\bcode (-?\d+)\b")
#: The words of a message or a command, without the signs around them.
_SAID = re.compile(r"[\w./:@=-]*\w")


class LastEnding:
    """How the last job on the chat's branch ended, and what was logged since."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._root = Path(session.workspace_path) if session.workspace_path else None
        *self._jobs, self._since = jobs(branch_events(session.event_log.all_events))
        self._before = [event for job in self._jobs for event in job]
        last = self._before[-1] if self._before else None
        self.needs = last.needs if isinstance(last, TurnComplete) else []
        #: What it named as left by an earlier job.
        self.before = last.before if isinstance(last, TurnComplete) else []

    @property
    def named_steps(self) -> bool:
        """Whether it named steps of the list, blocked or open."""
        return any(need.kind in ("blocked", "open") for need in self.needs)

    def over(self) -> bool:
        """Whether a goal written since then began another job, whose steps are its own."""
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

    def carry_into(self, work: JobChecks) -> None:
        """Give the checks it named that have not passed since to the turn's *work*."""
        said = [e for e in self._since if isinstance(e, UserTurn) and e.steer is None][-1:]
        message = " ".join(words_of(said))
        goes_on = not says_a_job([message])
        work.before = self._checks()
        for check in list(work.before):
            check.told = check.told and (not goes_on or _inline(check) == check.left)
            if not check.gone and (goes_on or _names_it(message, check)):
                work.count(check)

    def _checks(self) -> list[LeftCheck]:
        named = self._named_checks()
        if not named:
            return []
        work = JobChecks(self._session)
        before, since = _runs(self._before), _runs(self._since)
        work.track(before[_first_of_last_runs(before, named) :], self._root)
        # One line can leave two: `npm run lint; npm test` hides how the first ended.
        known = {(check.command, check.reason): check for check in work.left}
        left = [
            known.get((need.text, need.reason or "")) or self._unseen(need, before)
            for need in named
        ]
        for check, need in zip(left, named, strict=True):
            check.unsettled = need.kind == "unsettled"
            check.told = need not in self.needs
            check.files, check.steps = self._job_of(need)
        # An inline script has no name to be run again by: nobody can settle it.
        found = [replace(c, left=code, gone=True) for c in left if (code := _inline(c))]
        left = [replace(check, left=check.left - _inline(check)) for check in left]
        names = {name: check for check in left for name in check.left}
        # What ran in a turn without an ending: a pass settles, nothing is added.
        work.left = [check for check in left if check.left]
        work.track(since, self._root)
        for check in work.left:
            of = next((names[name] for name in check.left if name in names), None)
            if of is not None:
                check.told, check.files, check.steps = of.told, of.files, of.steps
                found += self._by_whether_it_runs(check, [*before, *since])
        return found

    def _by_whether_it_runs(self, check: LeftCheck, runs: Sequence[_Run]) -> list[LeftCheck]:
        """*check*, with the parts that can no longer be run apart."""
        command, output = _last_run(check.command, runs)
        gone = check.left & checks_gone(command, check.reason, output, self._root)
        parts = [replace(check, left=gone, gone=True), replace(check, left=check.left - gone)]
        return [part for part in parts if part.left]

    def _job_of(self, need: TurnNeed) -> tuple[frozenset[str], dict[str, str]]:
        """The files changed by the job that left *need*, and its list at the end.

        A job that only named it as from before had nothing to do with it. When
        several in a row left it, they were one piece of work.
        """
        files: frozenset[str] = frozenset()
        steps: dict[str, str] | None = None
        for at in reversed(range(len(self._jobs))):
            job = self._jobs[at]
            end = job[-1]
            if not isinstance(end, TurnComplete):
                break
            if any(left.text == need.text for left in end.needs):
                files |= self._files_of(job)
                steps = self._steps_at(at) if steps is None else steps
            elif all(left.text != need.text for left in end.before):
                break
        return files, steps or {}

    def _files_of(self, job: Sequence[DaemonEvent]) -> frozenset[str]:
        ran = (run for run in _runs(job) if took_effect(run[2]))
        own = (changed_files(name, args, self._root) for name, args, _ in ran)
        first, last = job[0].seq, job[-1].seq
        logged = self._session.event_log.all_events
        helped = helpers_files((e for e in logged if first <= e.seq <= last), self._root)
        return helped.union(*own)

    def _steps_at(self, at: int) -> dict[str, str]:
        """What was open or blocked on the list when job *at* ended. What was done
        says nothing: "Run the tests" is on every list."""
        lists = [e for job in self._jobs[: at + 1] for e in job if isinstance(e, TaskList)]
        items = lists[-1].items if lists else []
        return {item.content: item.status for item in items if item.status != "done"}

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
            for need in (*self.needs, *(n for n in self.before if n not in self.needs))
            if need.kind in ("check", "unsettled") and need.text not in items
        ]

    def _unseen(self, need: TurnNeed, runs: Sequence[_Run]) -> LeftCheck:
        """A check that *runs* no longer show as left, known by its command."""
        command, _ = _last_run(need.text, runs)
        line = read_line(command, self._root) or CheckLine({0: (command,)})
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
            line=command,
        )


def _inline(check: LeftCheck) -> frozenset[CheckName]:
    return frozenset(filter(inline_program, check.left))


def _last_run(shown: str, runs: Sequence[_Run]) -> tuple[str, str]:
    """The whole command that an ending names as *shown*, and what it printed last."""
    for name, arguments, result in reversed(runs):
        command = str(arguments.get("command") or "")
        if name == "shell" and shown_command(command) == shown:
            return command, result.output
    return shown, ""


def _names_it(message: str, check: LeftCheck) -> bool:
    """Whether the person's *message* names *check*: its command, the script it runs,
    or what kind of check it is ("the tests", "the build")."""
    said = f" {' '.join(re.findall(_SAID, message.casefold()))} ".replace(
        " type check", " typecheck"
    )
    for name in check.left:
        words = name[2:] if name[0] == "cd" else name
        script = words[1:2] if INTERPRETERS.match(words[0]) else ()
        for text in (check.command, " ".join(words), *(Path(file).name for file in script)):
            spoken = " ".join(re.findall(_SAID, text.casefold()))
            if spoken and f" {spoken} " in said:
                return True
        if any(f" {kind} " in said for kind in kinds_of(words)):
            return True
        if "test" in kinds_of(words) and " tests " in said:
            return True
    return False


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
