"""The checks a job ran, and those that still fail when it ends (TD-5520, TD-5521).

:class:`~tstd.work_checks.WorkChecks` answers the goal gate's question: did
any check pass after the last edit? How a review round and a job end needs
more, because the person reads it: a check that failed still fails until it
passes or the work changes, whatever else ran in between.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .check_commands import CheckLine, CheckName, changes_files, read_line
from .work_checks import WorkChecks, is_check

if TYPE_CHECKING:
    from .session import Session

#: Exit codes of a shell that could not start the command.
_NOT_STARTED = frozenset({126, 127})


@dataclass
class FailedCheck:
    """A check that failed, and has not passed since."""

    command: str
    code: int
    #: The parts of its line that still have to pass.
    left: frozenset[CheckName]
    line: CheckLine
    #: Files changed since, or it never ran to its end: any check that passes settles it.
    loose: bool = False

    @property
    def reason(self) -> str:
        return f"exited with code {self.code}"


class JobChecks(WorkChecks):
    """The turn's edits and checks, each check known by the command it runs."""

    def __init__(self, session: Session) -> None:
        super().__init__(session)
        self.failed: list[FailedCheck] = []
        # The checks that passed since the last edit.
        self._passed: set[CheckName] = set()

    def line_of(self, name: str, arguments: Mapping[str, Any]) -> CheckLine | None:
        """The check a command runs, or the background one whose output a call reads."""
        if name == "shell":
            return read_line(str(arguments.get("command") or ""))
        command = self._commands.get(str(arguments.get("job_id")))
        return read_line(command) if command is not None else None

    def _counts(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        if name != "shell":
            return is_check(name, arguments, root)
        command = str(arguments.get("command") or "")
        if changes_files(command):
            self._passed.clear()
            for check in self.failed:
                check.loose = True
        return self.line_of(name, arguments) is not None

    def _edit(self, doc: Path | None) -> None:
        super()._edit(doc)
        self.failed.clear()
        self._passed.clear()

    def _checked(self, code: int | None, command: str) -> None:
        line = read_line(command) or CheckLine(frozenset({(command,)}))
        passed = line.passed(code)
        if code is not None and passed is None:
            # It ran, and its exit code is another command's: nobody knows how it
            # ended, unless it passed before and nothing has changed since.
            if not line.names <= self._passed and not self.failed:
                self.last = None
            return
        super()._checked(code, command)
        if code is None:
            return
        if passed:
            self._settle(line)
        else:
            self._passed -= line.names
            self.failed = [f for f in self.failed if f.line.names != line.names]
            loose = code < 0 or code in _NOT_STARTED
            self.failed.append(
                FailedCheck(self.last_command or command, code, line.names, line, loose)
            )
        self._report()

    def _settle(self, line: CheckLine) -> None:
        """Take off what *line* passed, and what it cannot be told apart from."""
        self._passed |= line.names
        still: list[FailedCheck] = []
        for check in self.failed:
            check.left -= line.names
            if not check.left or check.loose:
                continue
            if check.line.one_off and check.line.interpreter == line.interpreter:
                # Code written for one run, replaced by other code: whether it checks
                # the same thing cannot be told, so it is no pass either.
                self.last = None
                self._passed -= line.names
                continue
            still.append(check)
        self.failed = still

    def _report(self) -> None:
        """What still fails is what the round and the ending say."""
        if not self.failed:
            self.unchecked = self.edited and self.last != "passed"
            return
        latest = self.failed[-1]
        self.last, self.last_command = "failed", latest.command
        self.unchecked, self.shortfall = self.edited, latest.reason
