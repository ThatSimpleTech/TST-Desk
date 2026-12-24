"""The checks a job ran, and those that never passed (TD-5520, TD-5521).

:class:`~tstd.work_checks.WorkChecks` answers the goal gate's question: did
any check pass after the last edit? How a review round and a job end needs
more, because the person reads it. No list of commands says which failure
matters: a server stopped on purpose and a ``diff`` fail like tests do. So a
failed check stays until it passes itself, and what passed after it decides
what the ending says:

- nothing did: it still fails (:attr:`JobChecks.failing`);
- something else did: nobody can tell, so the job is not checked, and the
  command is named (:attr:`JobChecks.unsettled`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .check_commands import CheckLine, CheckName, read_line
from .work_checks import WorkChecks, is_check

if TYPE_CHECKING:
    from .session import Session


@dataclass
class FailedCheck:
    """A check that failed, and has not passed since."""

    command: str
    code: int
    names: frozenset[CheckName]
    #: The parts of its line that still have to pass.
    left: frozenset[CheckName]
    #: Another check passed after it, or it ran again with its exit code hidden.
    unsettled: bool = False
    #: The work was edited after it ran.
    edited: bool = False

    @property
    def reason(self) -> str:
        return f"exited with code {self.code}"


class JobChecks(WorkChecks):
    """The turn's edits and checks, each check known by the command it runs."""

    def __init__(self, session: Session) -> None:
        super().__init__(session)
        #: Every check that failed and has not passed since, in the order they ran.
        self.failed: list[FailedCheck] = []
        # The checks that passed since the last edit.
        self._passed: frozenset[CheckName] = frozenset()

    @property
    def failing(self) -> list[FailedCheck]:
        """The failed checks with nothing passed after them."""
        return [check for check in self.failed if not check.unsettled]

    @property
    def unsettled(self) -> list[FailedCheck]:
        """The failed checks nobody can tell about: another check passed since."""
        return [check for check in self.failed if check.unsettled]

    def line_of(self, name: str, arguments: Mapping[str, Any]) -> CheckLine | None:
        """The check a command runs, or the background one whose output a call reads."""
        if name == "shell":
            return read_line(str(arguments.get("command") or ""))
        command = self._commands.get(str(arguments.get("job_id")))
        return read_line(command) if command is not None else None

    def _counts(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        if name != "shell":
            return is_check(name, arguments, root)
        return self.line_of(name, arguments) is not None

    def _rereads(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        # A note about a failure, read again, says nothing about what failed.
        return not self.failed and super()._rereads(name, arguments, root)

    def _edit(self, doc: Path | None) -> None:
        super()._edit(doc)
        self._passed = frozenset()
        for check in self.failed:
            check.edited = True

    def _checked(self, code: int | None, command: str) -> None:
        line = read_line(command) or CheckLine(frozenset({(command,)}))
        if code is not None and code < 0:
            code = None  # stopped from outside, a server say: it never ended
        passed = line.passed(code)
        if code is not None and passed is None:
            self._hidden(line)
            return
        super()._checked(code, command)
        if code is None:
            return
        if passed:
            self._pass(line)
        else:
            self._fail(line, code, self.last_command or command)
        self._report()

    def _hidden(self, line: CheckLine) -> None:
        """A run whose exit code is another command's: ``pytest | tail``.

        It says nothing about what other checks found. Of the same check, what
        was known no longer holds: a pass is not one any more, and a failure is
        open once the work was edited after it.
        """
        if self._passed & line.names:
            self._passed -= line.names
            self.last = None
        for check in self.failed:
            if check.edited and check.left & line.names:
                check.unsettled = True
        self._report()

    def _pass(self, line: CheckLine) -> None:
        self._passed |= line.names
        for check in self.failed:
            check.left -= line.names
            check.unsettled = True
        self.failed = [check for check in self.failed if check.left]

    def _fail(self, line: CheckLine, code: int, command: str) -> None:
        self._passed -= line.names
        for check in self.failed:
            if (check.names, check.code, check.edited) == (line.names, code, False):
                check.command = command
                return  # the same again, with nothing edited in between: no news
        self.failed = [check for check in self.failed if check.names != line.names]
        self.failed.append(FailedCheck(command, code, line.names, line.names))

    def _report(self) -> None:
        """What has not passed is what the round and the ending say."""
        if self.failing:
            latest = self.failing[-1]
            self.last, self.last_command = "failed", latest.command
            self.shortfall = latest.reason
        elif self.failed:
            self.last, self.last_command = None, self.failed[-1].command
        self.unchecked = self.edited and self.last != "passed"
