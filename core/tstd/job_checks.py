"""The checks a job ran, and what is known of each at its end (TD-5520, TD-5521).

:class:`~tstd.work_checks.WorkChecks` answers the goal gate's question: did
any check pass after the last edit? How a review round and a job end needs
more, because the person reads it. So every check keeps its last known result,
and one that has none, or a bad one, is left until it passes itself:

- it failed and nothing passed after its latest failure: it still fails
  (:attr:`JobChecks.failing`), and the person is needed;
- it failed and another check passed since, or its run gave no result (its exit
  code was hidden by a pipe, it was stopped, its program was not found, nobody
  read it to its end): the job is done but not checked, and the command is named
  (:attr:`JobChecks.unsettled`).

A hidden or stopped run counts only when its command is plainly a check
(:mod:`tstd.plain_checks`): a page fetched through ``head`` leaves nothing open.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .check_commands import CheckLine, CheckName, read_line
from .shell_edits import changes_files, shell_edits
from .work_checks import WorkChecks, is_check, shown_command

if TYPE_CHECKING:
    from .session import Session

HIDDEN = "gave no result: its exit code was hidden"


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
    #: The last ending named it, and it has not run since.
    carried: bool = False
    #: The parts that plainly test, build, lint or type-check.
    plain: frozenset[CheckName] = frozenset()

    @property
    def plainly(self) -> bool:
        """Whether what still has to pass is plainly a check."""
        return bool(self.left & self.plain)


class JobChecks(WorkChecks):
    """The turn's edits and checks, each check known by the command it runs."""

    def __init__(self, session: Session) -> None:
        super().__init__(session)
        self._root = Path(session.workspace_path) if session.workspace_path else None
        #: Every check that has not passed since it failed or gave no result.
        self.left: list[LeftCheck] = []
        # The checks that passed since the last edit.
        self._passed: frozenset[CheckName] = frozenset()

    @property
    def failing(self) -> list[LeftCheck]:
        """The checks that failed, with nothing passed after them."""
        return [check for check in self.left if check.failed and not check.unsettled]

    @property
    def unsettled(self) -> list[LeftCheck]:
        """The checks nobody can tell about."""
        return [check for check in self.left if not check.failed or check.unsettled]

    @property
    def carries(self) -> bool:
        """Whether a check the last ending named has not run since."""
        return any(check.carried for check in self.left)

    def drop_carried(self) -> None:
        """Leave the last job's checks out: this is another job."""
        self.left = [check for check in self.left if not check.carried]
        if not self.left and self._passed:
            self.last, self.unchecked = "passed", False

    def line_of(self, name: str, arguments: Mapping[str, Any]) -> CheckLine | None:
        """The check a command runs, or the background one whose output a call reads."""
        if name == "shell":
            return read_line(str(arguments.get("command") or ""), self._root)
        command = self._commands.get(str(arguments.get("job_id")))
        return read_line(command, self._root) if command is not None else None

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

    def _edit(self, doc: Path | None) -> None:
        super()._edit(doc)
        self._files_changed()

    def _other(self, name: str, arguments: Mapping[str, Any]) -> None:
        if name == "shell" and changes_files(str(arguments.get("command") or ""), self._root):
            self._files_changed()

    def _files_changed(self, untouched: frozenset[CheckName] = frozenset()) -> None:
        """What ran before says nothing any more, *untouched* aside."""
        self._passed &= untouched
        for check in self.left:
            check.edited = check.edited or not check.left <= untouched

    def _checked(self, code: int | None, command: str) -> None:
        line = read_line(command, self._root) or CheckLine({0: (command,)})
        edits = shell_edits(command, self._root)
        if edits.changes_first:
            self._files_changed()
        found = line.read(code)
        if found.failed:
            super()._checked(code, command)
        elif found.passed:
            super()._checked(0, command)
        elif found.unended or code is None:
            super()._checked(None, command)
        elif found.hidden & self._passed:
            self.ended += 1  # it passed before, with nothing edited since: that stands
        shown = shown_command(command)
        self._pass(found.passed)
        hidden = found.hidden - self._passed
        self._no_result(hidden, LeftCheck(shown, HIDDEN, hidden, hidden & line.plain, failed=False))
        ended = found.unended
        self._no_result(ended, LeftCheck(shown, found.why, ended, ended, failed=False))
        if found.failed:
            why = f"exited with code {code}"
            self._leave(LeftCheck(shown, why, found.failed, found.failed, plain=line.plain))
        if edits.changes:
            self._files_changed(edits.untouched)
        self._report()

    def _pass(self, names: frozenset[CheckName]) -> None:
        if not names:
            return
        self._passed |= names
        self._drop(names)
        for check in self.left:
            check.unsettled = True

    def _no_result(self, names: frozenset[CheckName], left: LeftCheck) -> None:
        """What was known of a check that failed stays known, until an edit."""
        for check in self.left:
            if check.failed and check.left & names:
                check.unsettled = check.unsettled or check.edited
                left.left -= check.left
        self._leave(left)

    def _leave(self, left: LeftCheck) -> None:
        """The latest run of a check is the one that counts."""
        self._passed -= left.left
        self._drop(left.left)
        if left.left:
            self.left.append(left)

    def _drop(self, names: frozenset[CheckName]) -> None:
        for check in self.left:
            check.left -= names
        self.left = [check for check in self.left if check.left]

    def _report(self) -> None:
        """What has not passed is what the round and the ending say."""
        if self.failing:
            latest = self.failing[-1]
            self.last, self.last_command = "failed", latest.command
            self.shortfall = latest.reason
        elif self.left:
            self.last, self.last_command = None, self.left[-1].command
        self.unchecked = self.edited and self.last != "passed"
