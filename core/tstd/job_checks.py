"""The checks a job ran, and what is known of each at its end (TD-5520, TD-5521).

:class:`~tstd.work_checks.WorkChecks` answers the goal gate's question: did
any check pass after the last edit? How a review round and a job end needs
more, because the person reads it. So every check keeps its last known result,
and one that has none, or a bad one, is left until it passes itself:

- it failed and nothing passed after its latest failure: it still fails
  (:attr:`JobChecks.failing`), and the person is needed;
- it failed and another check passed since, or its run gave no result (its exit
  code was hidden by a pipe, it was stopped, its program was not found, it still
  runs): the job is done but not checked, and the command is named
  (:attr:`JobChecks.unsettled`).

A hidden or stopped run counts only when its command is plainly a check
(:mod:`tstd.plain_checks`): a page fetched through ``head`` leaves nothing open.
An exit code that the command printed itself (``npm test; echo "exit=$?"``) is
not hidden (:mod:`tstd.line_codes`). A check that ran in the background is settled
by the exit code it ended with, whoever heard of that, as if it had ended before the
edits that came while it ran (TD-5602).

A check that an earlier job left is kept apart (:attr:`JobChecks.before`) until
this job touches it: it runs the check, changes a file of that job, or works on
one of its steps. From then on it is one of this job's (:mod:`tstd.last_ending`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .check_commands import (
    DID_NOT_RUN,
    LINE_ITSELF,
    CheckLine,
    CheckName,
    Reading,
    inline_program,
    read_line,
)
from .checks_gone import checks_gone
from .file_changes import FileChanges
from .line_codes import read_run
from .logging import redact_secrets
from .protocol import ToolCall
from .protocol import ToolResult as ToolResultEvent
from .shell_edits import shell_edits
from .shell_jobs import JOB_READERS
from .stop_check import clip_detail
from .work_checks import (
    HELPERS_WORK,
    WorkChecks,
    changed_files,
    is_check,
    shown_command,
    shown_file,
    took_effect,
)

if TYPE_CHECKING:
    from .protocol import DaemonEvent
    from .session import Session
    from .work_checks import Run

HIDDEN = "gave no result: its exit code was hidden"
#: Of a check that the line may have gone past.
NO_WORD = "did not run, or nobody knows how it ended"
#: A line that only asks whether a file or a folder is there: ``[ -d .venv ] || exit 1``.
_IS_THERE = re.compile(
    r"\s*(?:\[\s+-(?P<a>[def])\s+(?P<b>[\w./@+-]+)\s+\]|test\s+-(?P<c>[def])\s+(?P<d>[\w./@+-]+))"
    r"\s*(?:\|\|\s*exit(?:\s+\d+)?)?\s*"
)
#: What stands around what a command printed.
_HEADS = re.compile(r"\u2500\u2500 [\w ]+ \u2500\u2500|\(empty\)|\(none\)")
#: Tools whose work other agents do.
HELPERS = frozenset({"delegate", "workflow"})


@dataclass
class LeftCheck:
    """A check that failed or gave no result, and has not passed since."""

    command: str
    #: How it fell short, as the notes and the ending say it.
    reason: str
    names: frozenset[CheckName]
    #: The parts of its line that still have to pass.
    left: frozenset[CheckName]
    #: It ran to its end and failed; otherwise it gave no result.
    failed: bool = True
    #: Nobody can tell whether it still fails: another check passed after it, or
    #: it ran again after an edit without giving a result.
    unsettled: bool = False
    #: The work was edited after it ran.
    edited: bool = False
    #: The start and the end of what it printed, secrets taken out.
    output: str = ""
    #: The last ending named it, and it has not run since.
    carried: bool = False
    #: The parts that plainly test, build, lint or type-check.
    plain: frozenset[CheckName] = frozenset()
    #: What the job that left it changed, and its steps that were open or blocked at its end.
    files: frozenset[str] = frozenset()
    steps: frozenset[str] = frozenset()
    #: The whole command, which *command* may have cut short.
    line: str = ""
    #: The checks of *line* whose file or script was not there when it ran.
    missing: frozenset[CheckName] = frozenset()
    #: It can no longer be run, so only a run of it makes it count.
    gone: bool = False
    #: It is this job's own, and gone only for as long as its file is.
    aside: bool = False
    #: The last ending named it as from before: once is enough.
    told: bool = False
    #: The background job that runs it, until somebody knows how that ended.
    job: str = ""

    @property
    def plainly(self) -> bool:
        """Whether what still has to pass is plainly a check."""
        return bool(self.left & self.plain)


@dataclass
class RanCheck:
    """A command that ran, for :meth:`JobChecks.shown`."""

    command: str
    #: How each check on its line ended, in words.
    ended: str
    #: The end of what it printed.
    output: str
    #: It has a test, a build, a lint or a type check in it, or its tool says how it ended.
    plain: bool
    #: The files of the work changed since, as a person knows them.
    changed: dict[str, None] = field(default_factory=dict)
    #: The background job that still runs it.
    job: str = ""


#: :meth:`JobChecks.shown` has so many commands, each with so much of what it printed.
SHOWN_COMMANDS = 5
_SHOWN_LINES = 20
_SHOWN_CHARS = 1500


class JobChecks(WorkChecks):
    """The turn's edits and checks, each check known by the command it runs."""

    def __init__(self, session: Session, files: FileChanges | None = None) -> None:
        super().__init__(session, files)
        self._session = session
        self._began = self._logged()
        #: Where the log stood when a check last passed.
        self._passed_at = self._began
        self._root = Path(session.workspace_path) if session.workspace_path else None
        #: Every check that has not passed since it failed or gave no result.
        self.left: list[LeftCheck] = []
        #: Those an earlier job left, which say nothing of this one so far.
        self.before: list[LeftCheck] = []
        # The checks that passed since the last edit.
        self._passed: frozenset[CheckName] = frozenset()
        # The latest run of each command, and the call being taken in.
        self._runs: list[RanCheck] = []
        self._call: Run | None = None

    def _logged(self) -> int:
        """Where the log stands."""
        events = self._session.event_log.all_events
        return events[-1].seq if events else 0

    @property
    def failing(self) -> list[LeftCheck]:
        """The checks that failed, with nothing passed after them."""
        return [check for check in self.left if check.failed and not check.unsettled]

    @property
    def unsettled(self) -> list[LeftCheck]:
        """The checks nobody can tell about."""
        return [check for check in self.left if not check.failed or check.unsettled]

    @property
    def from_before(self) -> list[LeftCheck]:
        """What the ending names beside this job's own checks."""
        return [check for check in self.before if not check.told]

    def shown(self) -> list[RanCheck]:
        """The last commands that checked the work and how each ended, oldest first and
        without secrets: tests, builds, lints and type checks, and others where there is
        room."""
        plain = [ran for ran in self._runs if ran.plain][-SHOWN_COMMANDS:]
        room = SHOWN_COMMANDS - len(plain)
        others = [ran for ran in self._runs if not ran.plain][-room:] if room else []
        return [
            replace(
                ran,
                command=shown_command(redact_secrets(ran.command)),
                ended=redact_secrets(ran.ended),
                output=clip_detail(last_lines(redact_secrets(ran.output)), _SHOWN_CHARS),
            )
            for ran in self._runs
            if any(ran is one for one in (*plain, *others))
        ]

    def count(self, check: LeftCheck, names: frozenset[CheckName] | None = None) -> None:
        """Take *check*, or the part of it in *names*, as one of this job's."""
        part = check.left if names is None else check.left & names
        if part:
            self.left.append(replace(check, left=part, carried=True))
        check.left -= part
        self.before = [check for check in self.before if check.left]

    def set_gone_aside(self) -> None:
        """At the end of a turn: a check whose file or script was removed or renamed
        since it ran is named, and counts no more. One that never was there still
        counts: ``npm run tset`` checked nothing, and the job has to say so. A question
        whether something is there is answered by what is there now (TD-5580)."""
        self.left = [check for check in self.left if not self._is_there(check.line)]
        self.before = [check for check in self.before if not self._is_there(check.line)]
        self.left += [replace(check, aside=False) for check in self.before if check.aside]
        self.before = [check for check in self.before if not check.aside]
        for check in self.left:
            gone = check.left & checks_gone(check.line, "", "", self._root) - check.missing
            if gone:
                self.before.append(replace(check, left=gone, gone=True, told=False, aside=True))
                check.left -= gone
        self.left = [check for check in self.left if check.left]

    def _is_there(self, line: str) -> bool:
        """Whether *line* only asked for a file or a folder, and that is there."""
        asks = _IS_THERE.fullmatch(line)
        if asks is None or self._root is None:
            return False
        path = self._root / (asks["b"] or asks["d"])
        kind = asks["a"] or asks["c"]
        return path.is_dir() if kind == "d" else path.is_file() if kind == "f" else path.exists()

    def works_on(self, taken: Set[str]) -> None:
        """This job took up the steps *taken*: a check that the job of one left is its own."""
        for check in list(self.before):
            if not check.gone and check.steps & taken:
                self.count(check)

    def _take_in(self, call: Run, root: Path | None) -> bool:
        self._call = name, arguments, result = call
        if self.before and took_effect(result):
            self._changed(name, arguments)
        job = str(arguments.get("job_id")) if name in JOB_READERS else ""
        if job and took_effect(result) and job in self._begun_before():
            code = self._shell.job_exit_code(arguments, result)
            if code is not None:
                self._ended_late(job, code, result.output)
            return False
        checked = super()._take_in(call, root)
        if job and checked:
            self._is_over(job)
        return checked

    def _begun_before(self) -> frozenset[str]:
        """The jobs of checks begun before the last edit, or in another turn, that nobody
        knows the end of."""
        of_checks = {check.job for check in (*self.left, *self.before)}
        jobs = of_checks.union(ran.job for ran in self._runs) - {""}
        return frozenset(job for job in jobs if not self._shell.reads("wait_for", {"job_id": job}))

    def _ended_late(self, job: str, code: int, output: str) -> None:
        """A check ended that began before the work was changed (TD-5602). It counts as one
        that ended before that: what came since stands, such as a later run of the same."""
        for checks in (self.left, self.before):
            for check in [check for check in checks if check.job == job]:
                then = self._as_if_run(check.line, code, output)
                found = then.left
                if check.failed:  # it had failed before too: that stands where this says nothing
                    found = [left for left in found if left.failed]
                    known = then._passed.union(*(left.left for left in found))
                    found.append(replace(check, left=check.left - known, job=""))
                found = [
                    replace(
                        left,
                        left=left.left & check.left,
                        unsettled=left.unsettled or check.unsettled,
                        edited=check.edited,
                        files=check.files,
                        steps=check.steps,
                    )
                    for left in found
                ]
                at = next(at for at, one in enumerate(checks) if one is check)
                checks[at : at + 1] = found
        self.left = [check for check in self.left if check.left]
        self.before = [check for check in self.before if check.left]
        for ran in self._runs:
            if ran.job == job:
                now = self._as_if_run(ran.command, code, output)._runs[-1]
                ran.ended, ran.output, ran.job = now.ended, now.output, ""

    def has_ended(self, command: str) -> bool:
        """Whether the last run of *command*, as an ending names it, is known to be over."""
        return any(shown_command(ran.command) == command and not ran.job for ran in self._runs)

    def _as_if_run(self, command: str, code: int, output: str) -> JobChecks:
        """What a run of *command* alone would have said."""
        alone = JobChecks(self._session)
        alone._output = output
        alone._checked(code, command)
        return alone

    def _is_over(self, job: str) -> None:
        for check in (*self.left, *self.before):
            check.job = check.job if check.job != job else ""
        for ran in self._runs:
            ran.job = ran.job if ran.job != job else ""

    def _goes_on_as(self) -> str:
        """The background job that the call being taken in began or read."""
        name, arguments, result = self._call or ("", {}, None)
        if name == "shell" and result is not None:
            return self._shell.started(result) or ""
        return str(arguments.get("job_id")) if name in JOB_READERS else ""

    def _changed(self, name: str, arguments: Mapping[str, Any]) -> None:
        files = changed_files(name, arguments, self._root, self.files)
        if name in HELPERS:
            logged = self._session.event_log.all_events
            files |= helpers_files((e for e in logged if e.seq > self._began), self._root)
        for check in list(self.before):
            if files & check.files and not check.gone:
                self.count(check)

    def line_of(self, name: str, arguments: Mapping[str, Any]) -> CheckLine | None:
        """The check a command runs, or the background one whose output a call reads."""
        command = self._command_of(name, arguments)
        return read_line(command, self._root) if command is not None else None

    def _command_of(self, name: str, arguments: Mapping[str, Any]) -> str | None:
        if name == "shell":
            return str(arguments.get("command") or "")
        return self._commands.get(str(arguments.get("job_id")))

    def read_as(
        self, name: str, arguments: Mapping[str, Any], code: int | None, output: str
    ) -> tuple[CheckLine | None, int | None]:
        """The check of a call that ended with *code*, with what is known of how each part
        of it did, and the code that is its own (:func:`tstd.line_codes.read_run`)."""
        command = self._command_of(name, arguments)
        return (None, code) if command is None else read_run(command, code, output, self._root)

    def stands(self, line: CheckLine) -> bool:
        """Whether a check of *line* passed since the last edit, so that running it
        again with its exit code hidden takes nothing back."""
        return bool(line.names & self._passed)

    def _counts(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        if name != "shell":
            return is_check(name, arguments, root)
        return self.line_of(name, arguments) is not None

    def _rereads(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        # A note about a failure, read again, says nothing about what failed.
        return not self.left and super()._rereads(name, arguments, root)

    def _written(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> list[str]:
        if name not in HELPERS:
            return super()._written(name, arguments, root)
        logged = self._session.event_log.all_events
        files = helpers_files((e for e in logged if e.seq > self._passed_at), root)
        return sorted(shown_file(f, root) for f in files) or [HELPERS_WORK]

    def _edit(
        self,
        file: Path | None,
        names: Sequence[str],
        untouched: frozenset[CheckName] = frozenset(),
    ) -> None:
        for ran in self._runs:
            ran.changed.update(dict.fromkeys(names))
        super()._edit(file, names, untouched)

    def _files_changed(self, untouched: frozenset[CheckName] = frozenset()) -> None:
        self._passed &= untouched
        for check in (*self.left, *self.before):
            check.edited = check.edited or not check.left <= untouched

    def _checked(self, code: int | None, command: str) -> None:
        read, code = read_run(command, code, self._output, self._root)
        own, line = code, read or CheckLine({0: (command,)})
        found = line.read(code)
        self._ran_now(command, line, found, code)
        # What an inline script did in another job is over, whatever a pipe hides now.
        ran = line.names - {name for name in found.hidden if inline_program(name)}
        for check in list(self.before):
            self.count(check, ran)
        self._passed -= found.surely  # `! npm test` that ended with 0
        if found.failed and code is not None:
            code = found.failed_with(code)
            super()._checked(code, command)
        elif found.passed:
            super()._checked(0, command)
            self._passed_at = self._logged()
        elif found.unended or code is None:
            super()._checked(None, command)
        elif found.hidden & self._passed:
            self.ended += 1  # it passed before, with nothing edited since: that stands
        shown = shown_command(command)
        self._pass(found.passed)
        # (What the folder says is true of this run, not of the one that ended with 1.)
        guessed = replace(line, known={}, told=None).read(1).guessed
        if code == 0 and (guessed or any(LINE_ITSELF in left.names for left in self.left)):
            # Its question said that something was wrong. The same line says now that it is not.
            self._forget(command)
        hidden = found.hidden - self._passed
        # `pytest tests/test_try.py; rm tests/test_try.py`: it was there.
        removed = shell_edits(command, self._root).removed
        there = [rf"\b{re.escape(Path(file).stem)}\b" for file in removed]
        missing = frozenset(
            name
            for name in checks_gone(command, "", "", self._root)
            if not any(re.search(file, " ".join(name)) for file in there)
        )
        # A code that no known end explains is that of one of the others.
        unexplained = bool(code and line.told) and not (found.failed or found.unended)
        open_now = hidden if unexplained else hidden & line.plain
        left = LeftCheck(shown, HIDDEN, hidden, open_now, False)
        left = replace(left, line=command, missing=missing)
        self._no_result(hidden, left)
        ended, job = found.unended, self._goes_on_as() if own is None else ""
        left = replace(left, names=ended, left=ended, job=job)
        self._no_result(ended, replace(left, reason=found.why))
        if found.failed:
            why, failed = _why_it_failed(line, found, code), found.failed
            left = replace(left, reason=why, names=failed, left=failed, failed=True, job="")
            left = replace(left, plain=line.plain)
            if found.guessed:  # known by its line, so the failures of other lines stay
                self._passed -= failed
                self._forget(command)
                self._keep(left)
            else:
                self._leave(left)
                if not own:  # else the line says itself that it failed
                    self._passed_instead(found.passed_instead)

    def _ran_now(self, command: str, line: CheckLine, found: Reading, code: int | None) -> None:
        tool = self._call[0] if self._call is not None else "shell"
        by_tool = tool != "shell" and command.split(" ", 1)[0] == tool
        if by_tool and self._call is not None and self._call[2].check_code is None:
            return  # a look at the page: it ran, and says nothing of how the page is
        self._runs = [ran for ran in self._runs if ran.command.split() != command.split()]
        ended = how_it_ended(line, found, code)
        job = self._goes_on_as() if code is None else ""
        plain = by_tool or bool(line.plain)
        self._runs.append(RanCheck(command, ended, self._output, plain, job=job))

    def _passed_instead(self, names: frozenset[CheckName]) -> None:
        """Another check of the line passed in the place of *names*, which failed. Nobody can
        tell whether that settles them."""
        for check in self.left:
            check.unsettled = check.unsettled or check.left <= names

    def _pass(self, names: frozenset[CheckName]) -> None:
        if not names:
            return
        self._passed |= names
        self._drop(names)
        for check in (*self.left, *self.before):
            check.unsettled = True

    def _no_result(self, names: frozenset[CheckName], left: LeftCheck) -> None:
        """What was known of a check that failed stays known, until an edit."""
        for check in self.left:
            if check.failed and check.left & names:
                check.job = left.job
                check.unsettled = check.unsettled or check.edited
                left.left -= check.left
        self._leave(left)

    def _leave(self, left: LeftCheck) -> None:
        """The latest run of a check is the one that counts."""
        self._passed -= left.left
        self._drop(left.left)
        if left.left:
            self._keep(left)

    def _keep(self, left: LeftCheck) -> None:
        self.left.append(replace(left, output=clip_detail(redact_secrets(self._output))))

    def _forget(self, line: str) -> None:
        """What *line* left is over: it ran again, perhaps as an ending shows it, with
        its blanks and line breaks folded."""
        self.left = [left for left in self.left if left.line.split() != line.split()]

    def _drop(self, names: frozenset[CheckName]) -> None:
        """*names* ran again; an inline script did when any other of its program does."""
        programs = {inline_program(name) for name in names} - {None}
        for check in self.left:
            check.left -= names
            check.left -= {name for name in check.left if inline_program(name) in programs}
        self.left = [check for check in self.left if check.left]


def _why_it_failed(line: CheckLine, found: Reading, code: int | None) -> str:
    """``exited with code 1``, and which of the line's checks did where that is known:
    ``exited with code 1: npm test``."""
    codes = dict(found.codes)
    if len(found.failed) == 1 and code is not None and not found.guessed:
        codes = codes or dict.fromkeys(found.failed, code)
    if len(line.names) < 2 or not codes:
        return f"exited with code {code}"
    ends = (f"code {its}: {shown_name(line, name)}" for name, its in codes.items())
    return shown_command(redact_secrets(f"exited with {'; '.join(ends)}"))


def shown_name(line: CheckLine, name: CheckName) -> str:
    """The check *name* as *line* has it, and its folder: ``npm run lint in web``."""
    stands = [k for k, check in line.checks.items() if check == name]
    words = " ".join(line.found[stands[-1]].words if line.found and stands else name)
    return f"{words} in {name[1]}" if name[0] == "cd" and line.found else words


def how_it_ended(line: CheckLine, found: Reading, code: int | None) -> str:
    """How each check of *line*, which ended with *code*, came out: ``passed``, or
    ``npm run lint: passed; npm test: failed (exit code 1)`` for more than one."""
    one_of = len(found.failed - found.codes.keys()) > 1  # the code is the one of one of these
    said = {}
    for _, name in sorted(line.checks.items()):
        if name in found.passed:
            how = "passed"
        elif name in found.codes:
            how = f"failed (exit code {found.codes[name]})"
        elif name in found.failed:
            how = f"{'this or another of them ' if one_of else ''}failed (exit code {code})"
        elif name in found.unended:
            how = found.why
        elif line.told is not None and name in line.told.never:
            how = DID_NOT_RUN
        else:
            how = HIDDEN if name in found.hidden else NO_WORD
        said[name] = how
    ends = [f"{shown_name(line, name)}: {how}" for name, how in said.items()]
    if LINE_ITSELF in found.failed:
        ends.append(f"the line itself ended with code {code}")
    return "; ".join(ends) if len(ends) > 1 else next(iter(said.values()))


def last_lines(output: str) -> str:
    """The last lines that a command printed, going by its result."""
    lines = output.splitlines()
    begins = [n for n, text in enumerate(lines) if text.startswith("\u2500\u2500 ")]
    if begins:
        lines = [text for text in lines[begins[0] :] if not _HEADS.fullmatch(text)]
    return "\n".join([text for text in lines if text.strip()][-_SHOWN_LINES:])


def helpers_files(events: Iterable[DaemonEvent], root: Path | None) -> frozenset[str]:
    """The files that helpers changed in *events*, or are changing: a call whose
    result has not come yet counts too."""
    calls = {}
    for e in events:
        if isinstance(e, ToolCall) and e.worker_id is not None:
            calls[e.worker_id, e.tool_call_id] = e
        elif isinstance(e, ToolResultEvent) and e.worker_id is not None and not took_effect(e):
            calls.pop((e.worker_id, e.tool_call_id), None)
    return frozenset().union(*(changed_files(e.name, e.arguments, root) for e in calls.values()))
