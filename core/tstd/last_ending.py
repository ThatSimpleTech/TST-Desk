"""What the last ending named stays until it is settled (TD-5521).

A job that ended with "Needs you" or "Done, not checked" named what was left: a
check that had not passed, a step that was blocked or still open.

One rule says what such a thing has to do with the next job (:class:`Asked`, and what
the job works on). It **counts** when the person's message is a go-ahead ("continue"), or
when the job works on it. For a check that is a step that was open or blocked then, a file
that job changed, or a run of the check itself (:class:`~tstd.job_checks.JobChecks`); for
a step, that the agent takes it up in its list (``todo_loop.py``). A check counts too when
the message names it, or says no job by itself. Otherwise it says nothing of the job, and a
blocked step does not make it wait for the person. The ending **names** it once more, as
from before, so that a wrong guess can be seen, and the ones after that no more, until a
plain go-ahead or, for a step, a message that names it. A step that the agent says again it
needs the user for is named each time.

A check that counts is one that has not passed since. A check that can no longer be run
(:mod:`tstd.checks_gone`) is only named, and so is an inline script
(``python3 - <<'PY'``): once mended, it is another one. A step that counts is the job's
own once the agent works on it, and all of them are after a plain go-ahead. After a
message of its own a step that it seems to name is put to the agent with the comparison:
the words of a step are also in "not yet", so whether the message asks for it is not read
out of them. "Goal: met" is the answer that it does not, and the step is from before like
any other. Without that answer it leaves the job "Done, not checked" while it is still
open. A short message that is no go-ahead ("Make an icon.") may well be another job, so the
open steps stay from before.
Whether a goal was written has no part in it: a model words its goal anew for the
same work, and writes none for other work.

All of it is read from the log, so it survives a restart and follows the branch.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .app_goal import says_a_job, words_of
from .branch_log import branch_events, jobs
from .check_commands import STILL_RAN, CheckLine, CheckName, inline_program, read_line
from .checks_gone import checks_gone
from .clip_text import keep_start
from .goal_end import NEVER_MADE, says_go_on
from .job_checks import HIDDEN, JobChecks, LeftCheck, helpers_files, shown_name
from .plain_checks import INTERPRETERS, kinds_of
from .protocol import (
    DaemonEvent,
    StopCheck,
    TaskList,
    TaskListItem,
    ToolCall,
    TurnComplete,
    TurnNeed,
    UserTurn,
    WorkGoal,
)
from .protocol import ToolResult as ToolResultEvent
from .task_list import explained, names_step, shares_word
from .tools.results import ToolResult
from .turn_outcome import NEED_TEXT_CHARS
from .turn_wait import GO_ON
from .unmerged import UNMERGED
from .work_checks import changed_files, shown_command, took_effect

if TYPE_CHECKING:
    from .session import Session

_Run = tuple[str, Mapping[str, Any], ToolResult]
#: The kinds of what an ending names that are open or blocked steps of its own job.
_STEPS = frozenset({"blocked", "open", "left"})
#: `exited with code 1`, `ran out of time (exit code 124)`.
_CODE = re.compile(r"\bcode (-?\d+)\b")
#: The words of a message or a command, without the signs around them.
_SAID = re.compile(r"[\w./:@=-]*\w")


class Asked:
    """What the person's *message* says of the checks and the steps an earlier job left."""

    def __init__(self, message: str) -> None:
        self._message = message
        #: It says no job by itself: a go-ahead, or a few words that may be an answer.
        self.no_job = not says_a_job([message])
        #: It is a plain go-ahead: what an ending has named may be named again.
        self.goes_on = says_go_on(message)

    def names(self, left: LeftCheck | TaskListItem) -> bool:
        """Whether the message names that check, or that step."""
        if isinstance(left, LeftCheck):
            return _names_it(self._message, left)
        return names_step(self._message, left.content)

    def names_file(self, files: str) -> bool:
        """Whether the message names one of the *files*, as an ending lists them."""
        said = {Path(word).name for word in re.findall(_SAID, self._message.casefold())}
        return any(Path(file).name in said for file in files.casefold().split(", "))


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

    def never_made(self) -> list[str]:
        """The files it named for a change that was never made, those that are there now aside."""
        named = [need.text for need in self.needs if need.reason == NEVER_MADE]
        return [file for file in named if not (self._root and (self._root / file).exists())]

    def _asked(self) -> Asked:
        """What the message that this turn answers says."""
        said = [e for e in self._since if isinstance(e, UserTurn) and e.steer is None][-1:]
        if said and said[0].from_app:
            return Asked(GO_ON)
        return Asked(" ".join(words_of(said)))

    def conflict(self) -> tuple[str, bool] | None:
        """The files it named that git could not merge, and whether the message goes on with
        them. One told as from before is told again only then (TD-5605)."""
        asked = self._asked()
        for told, needs in ((False, self.needs), (True, self.before)):
            for need in needs:
                if need.reason != UNMERGED:
                    continue
                own = asked.goes_on if told else asked.no_job
                own = own or asked.names_file(need.text)
                return (need.text, own) if own or not told else None
        return None

    def carry_into(self, work: JobChecks) -> None:
        """Give the checks it named that have not passed since to the turn's *work*."""
        asked = self._asked()
        work.before = self._checks()
        for check in list(work.before):
            check.told = check.told and (not asked.goes_on or _inline(check) == check.left)
            if not check.gone and (asked.no_job or asked.names(check)):
                work.count(check)

    def told_steps(self) -> dict[str, TurnNeed]:
        """The steps that an ending has named as from before, as it named them: once is
        enough, until a plain go-ahead, a message that names the step or a job that has it
        as its own."""
        told: dict[str, TurnNeed] = {}
        for event in (*self._before, *self._since):
            if isinstance(event, TurnComplete):
                named = [need for need in event.before if need.kind in _STEPS | {"short"}]
                told.update({need.text: need for need in named})
                for need in event.needs:
                    told.pop(need.text, None)
            elif isinstance(event, UserTurn) and event.steer is None:
                if Asked(" ".join(words_of([event]))).goes_on:
                    told.clear()
        now = words_of(self._since)
        return {n: need for n, need in told.items() if not any(names_step(w, n) for w in now)}

    def goal_of(self, steps: Collection[str]) -> WorkGoal | None:
        """The goal of the last job that ended with one of *steps* still to do, or None."""
        for n, job in reversed(list(enumerate(self._jobs, start=1))):
            ended = job[-1] if job else None
            needs = ended.needs if isinstance(ended, TurnComplete) else []
            if any(need.kind in _STEPS and need.text in steps for need in needs):
                lists = [e for events in self._jobs[:n] for e in events if isinstance(e, TaskList)]
                return lists[-1].goal if lists else None
        return None

    def may_bring(self, step: TaskListItem) -> bool:
        """Whether a message since then may bring what *step* waits for: it has a word of it.
        "The photo is in the folder now." has one of "Photo of the shop"."""
        name = explained(step.content)[0] if step.by_app else step.content
        return any(shares_word(words, name) for words in words_of(self._since))

    def is_asked(self) -> bool:
        """Whether the last message since then is a question."""
        return any(
            words.rstrip(" *_)\"'\u201d").endswith("?") for words in words_of(self._since)[-1:]
        )

    def _checks(self) -> list[LeftCheck]:
        named = self._named_checks()
        if not named:
            return []
        work = JobChecks(self._session)
        before, since = runs_of(self._before), runs_of(self._since)
        work.track(before[_first_of_last_runs(before, named) :], self._root)
        # One line can leave two: `npm run lint; npm test` hides how the first ended.
        known = {(check.command, check.reason): check for check in work.left}
        left = []
        for need in named:
            check = known.get((need.text, need.reason or ""))
            if check is None and need.reason == STILL_RAN and work.has_ended(need.text):
                # The log has a read from when it ran; how it ended since is known (TD-5602).
                check = next((c for c in work.left if c.command == need.text), None)
                if check is None:
                    continue  # it passed
            elif check is None or check.failed or not check.job:
                check = check or self._unseen(need, before)
                check.unsettled = need.kind == "unsettled"
            check.told = need not in self.needs
            check.files, check.steps = self._job_of(need)
            left.append(check)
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

    def _job_of(self, need: TurnNeed) -> tuple[frozenset[str], frozenset[str]]:
        """The files changed by the job that left *need*, and its own steps that were open
        or blocked at its end. What was done says nothing: "Run the tests" is on every list.

        A job that only named it as from before had nothing to do with it. When
        several in a row left it, they were one piece of work.
        """
        files: frozenset[str] = frozenset()
        steps: frozenset[str] | None = None
        for job in reversed(self._jobs):
            end = job[-1]
            if not isinstance(end, TurnComplete):
                break
            if any(left.text == need.text for left in end.needs):
                files |= self._files_of(job)
                own = frozenset(left.text for left in end.needs if left.kind in _STEPS)
                steps = own if steps is None else steps
            elif all(left.text != need.text for left in end.before):
                break
        return files, steps or frozenset()

    def _files_of(self, job: Sequence[DaemonEvent]) -> frozenset[str]:
        ran = (run for run in runs_of(job) if took_effect(run[2]))
        own = (changed_files(name, args, self._root) for name, args, _ in ran)
        first, last = job[0].seq, job[-1].seq
        logged = self._session.event_log.all_events
        helped = helpers_files((e for e in logged if first <= e.seq <= last), self._root)
        return helped.union(*own)

    def _named_checks(self) -> list[TurnNeed]:
        """The commands it named. The done-check's items are left out: the
        done-check runs again at the end of every turn."""
        items = {
            keep_start(item.item, NEED_TEXT_CHARS, "")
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
    if named := frozenset(name for name in line.names if f": {shown_name(line, name)}" in reason):
        return line.names if reason.endswith("\u2026") else named
    code = _CODE.search(reason)
    found = line.read(int(code.group(1)) if code is not None else None)
    return found.failed or found.unended or line.names


def runs_of(events: Sequence[DaemonEvent]) -> list[_Run]:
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
                check_code=e.check_code,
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
