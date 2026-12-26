"""Whether a check passed after the last edit (TD-5481, TD-5502, TD-5521).

The goal's item question rests on it (``goal_steps.py``), and so does how a
job ends (``turn_outcome.py``): one reading of the same calls for both.

A check is :func:`is_check`: a command off the read-only list, or
a browser or desktop tool. When every edit since the last check was to a
document, re-reading one of them is the check. For a step of the list a look at the
work is one too (:class:`StepChecks`); how the job ends asks for more.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .autonomy.dod import shell_exit_code
from .look_only import looks_only
from .scratch import SCRATCH_PARTS
from .shell_edits import shell_edits
from .shell_read_only import READ_ONLY_ENTRIES
from .shell_read_only import match as read_only_match
from .worker_jobs import STOPPED_CODE

if TYPE_CHECKING:
    from .protocol import ToolResult as ToolResultEvent
    from .session import Session
    from .tools.results import ToolResult

#: Tools whose call changes the work. ``shell`` is a change unless the
#: fixed read-only list (TD-5103) covers the whole command line, or every
#: command of it only looks (:mod:`tstd.look_only`).
CHANGING_TOOLS = frozenset({"fs_write", "fs_edit", "delegate", "workflow"})

#: The fixed read-only list as the matcher takes it.
_READ_ONLY = frozenset(READ_ONLY_ENTRIES)


def is_change(name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
    """True when the call changes the work: a write, an edit, a delegate, or a shell
    command that does more than look (``df``, ``which`` and ``uname`` only look)."""
    if name in CHANGING_TOOLS:
        return True
    return _off_the_list(name, arguments, root) and not looks_only(str(arguments.get("command")))


def _off_the_list(name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
    """True for a shell command the read-only list does not cover."""
    if name != "shell":
        return False
    command = arguments.get("command")
    if not isinstance(command, str) or not command.strip():
        return True
    return not read_only_match(command, _READ_ONLY, root)


def changes_the_work(name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
    """True for a call whose change a review round must check again: a file write or
    edit outside the chat's scratch folder, by a file tool or a shell command that
    says so (:mod:`tstd.shell_edits`), a delegate or a workflow.

    A check script the model writes to its scratch folder is how it checks,
    not a change to the work.
    """
    if name == "shell":
        edits = shell_edits(str(arguments.get("command") or ""), root)
        return bool(edits.before or edits.after)
    if name not in CHANGING_TOOLS:
        return False
    path = arguments.get("path")
    if name not in ("fs_write", "fs_edit") or root is None or not isinstance(path, str):
        return True
    target = os.path.normpath(os.path.join(root, path))
    scratch = os.path.normpath(os.path.join(root, *SCRATCH_PARTS))
    try:
        return os.path.commonpath([target, scratch]) != scratch
    except ValueError:  # another drive
        return True


def changed_files(name: str, arguments: Mapping[str, Any], root: Path | None) -> frozenset[str]:
    """The files of the work that the call writes or removes, as far as it names them."""
    if name == "shell":
        edits = shell_edits(str(arguments.get("command") or ""), root)
        files = [*edits.before, *edits.after, *edits.removed]
    else:
        written = name in ("fs_write", "fs_edit") and changes_the_work(name, arguments, root)
        files = [str(arguments.get("path") or "")] if written else []
    return frozenset(os.path.normpath(os.path.join(root or "", file)) for file in files if file)


def shown_file(file: str, root: Path | None) -> str:
    """*file* of the work as a person knows it."""
    if root is not None and os.path.isabs(file) and file.startswith(f"{root}{os.sep}"):
        file = os.path.relpath(file, root) + (os.sep if file.endswith(os.sep) else "")
    return "the project folder" if os.path.normpath(file) in (".", str(root)) else file


def is_check(name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
    """True when the call runs the work or looks at it (TD-5481, TD-5482): a shell
    command the read-only list does not cover (tests, a build, a script), or a
    browser or desktop tool.

    File reads, searches, edits, the todo list, web tools, MCP tools,
    delegate and consult are not checks: they show what was written, not
    what it does.
    """
    if name.startswith(("browser_", "desktop_")):
        return True
    return _off_the_list(name, arguments, root)


#: The job a shell result says it started, or moved the command to (TD-5137).
_JOB_STARTED = re.compile(r"\bbackground job (job-\d+)\b")


#: How a job's output begins once the job has ended.
_JOB_ENDED = re.compile(r"job-\d+: exited with code (-?\d+)\b")


class ShellChecks:
    """How shell checks ended, also those that run as background jobs (TD-5502).

    The dispatcher calls a command that exits with 1 a success: it ran. What it
    says of the work is in its exit code, which a job only has later.
    """

    def __init__(self, session: Session) -> None:
        self._session = session
        self._jobs: set[str] = set()

    def forget(self) -> None:
        """Checks started so far no longer count: the work has changed since."""
        self._jobs.clear()

    def exit_code(self, result: ToolResult) -> int | None:
        """The check's exit code, or None with its background job kept to read later."""
        job = self.started(result)
        if job is not None:
            self._jobs.add(job)
        return shell_exit_code(result.output)

    @staticmethod
    def started(result: ToolResult) -> str | None:
        """The background job the command became, or None."""
        if shell_exit_code(result.output) is not None:
            return None
        started = _JOB_STARTED.search(result.output)
        return started.group(1) if started is not None else None

    def reads(self, name: str, arguments: Mapping[str, Any]) -> bool:
        """Whether the call reads the output of a check that went to the background."""
        return name == "shell_job_output" and arguments.get("job_id") in self._jobs

    def job_exit_code(self, arguments: Mapping[str, Any], result: ToolResult) -> int | None:
        """The exit code of the job :meth:`reads` found, or None while it runs.

        A restart forgets the job; what the call returned still says how it ended.
        """
        job = self._session.shell_jobs.get(str(arguments["job_id"]))
        if job is not None:
            return job.exit_code
        ended = _JOB_ENDED.match(result.output)
        return int(ended.group(1)) if ended is not None else None


#: Calls that edit the work, so a check has to run again after them.
EDIT_TOOLS = CHANGING_TOOLS

#: Writing whose check is a re-read against the request (TD-5481). Not
#: HTML: a page is visual, so its check is a screenshot.
DOC_SUFFIXES = frozenset({".md", ".markdown", ".txt", ".rst", ".adoc", ".tex", ".org"})

#: How a check that runs as a background job fell short so far.
NOT_ENDED = "has not finished"

_COMMAND_CHARS = 200

#: How many changed files are named before the rest are counted.
_FILES_NAMED = 5
#: Stands for the files of a helper that named none.
HELPERS_WORK = "the work of a helper"


def took_effect(result: ToolResult | ToolResultEvent) -> bool:
    """Whether the call did something: it succeeded, or it is a helper that was
    cut off, whose edits so far are in the files (TD-5501)."""
    return result.status == "success" or result.error_code == STOPPED_CODE


def _doc_path(name: str, arguments: Mapping[str, Any], root: Path | None) -> Path | None:
    """The document file a file tool call names, resolved, or None."""
    path = arguments.get("path")
    if name not in ("fs_write", "fs_edit", "fs_read") or not isinstance(path, str):
        return None
    resolved = Path(root, path).resolve() if root is not None else Path(path).resolve()
    return resolved if resolved.suffix.lower() in DOC_SUFFIXES else None


class WorkChecks:
    """The turn's edits and checks, in the order they ran."""

    def __init__(self, session: Session) -> None:
        self.edited = False
        # An edit ran and no check has passed since.
        self.unchecked = False
        # How the check that ran since that edit fell short, as the notes say
        # it, or None when none ran (TD-5502).
        self.shortfall: str | None = None
        # The last check to end since the last edit, and the command it ran.
        self.last: Literal["passed", "failed"] | None = None
        self.last_command: str | None = None
        # How many checks have ended this turn, whatever came of them.
        self.ended = 0
        # What was edited since a check last passed; None until one has.
        self._since_pass: list[str] | None = None
        # The background jobs that are checks begun since the last edit.
        self._shell = ShellChecks(session)
        self._commands: dict[str, str] = {}
        # The documents the latest edits since a check wrote, or None when
        # one was not a document: re-reading one of them is their check.
        self._docs: set[Path] | None = set()

    @property
    def changed_since_pass(self) -> str | None:
        """The files edited after the last check that passed, or None when there are none."""
        files = self._since_pass
        if not files:
            return None
        for shown in range(min(len(files), _FILES_NAMED), 0, -1):
            more = f" and {len(files) - shown} more" if len(files) > shown else ""
            text = ", ".join(files[:shown]) + more
            if len(text) <= _COMMAND_CHARS:
                return text
        return f"…{text[1 - _COMMAND_CHARS :]}"

    def track(
        self,
        ran: Sequence[tuple[str, Mapping[str, Any], ToolResult]],
        root: Path | None,
    ) -> bool:
        """Take in the calls that *ran*; True when a check was among them."""
        checked = False
        for name, arguments, result in ran:  # in the order they ran (TD-5500)
            if not took_effect(result):
                continue
            if name in EDIT_TOOLS and not changes_the_work(name, arguments, root):
                continue  # a check script in the scratch folder leaves the last check standing
            if name in EDIT_TOOLS:
                files = self._written(name, arguments, root)
                self._edit(_doc_path(name, arguments, root), files)
            elif name == "shell":
                checked = self._ran(arguments, result, root) or checked
            elif self._counts(name, arguments, root):
                checked = True
                self._checked(0, name)
            elif self._shell.reads(name, arguments):
                command = self._commands.get(str(arguments["job_id"]), name)
                code = self._shell.job_exit_code(arguments, result)
                self._checked(code, command)
                if code is not None:
                    self._wrote(shell_edits(command, root).after, root)
            elif self._rereads(name, arguments, root):
                checked = True
                self._checked(0, name)
            else:
                checked = self._other(name, arguments) or checked
        return checked

    def _ran(self, arguments: Mapping[str, Any], result: ToolResult, root: Path | None) -> bool:
        """A command ran: what it edited, and True when it was a check too."""
        command = _command("shell", arguments)
        edits = shell_edits(command, root)
        self._wrote(edits.before, root)
        job = self._shell.started(result)
        counts = self._counts("shell", arguments, root) and not edits.only
        if counts:
            if job is not None:
                self._commands[job] = command
            self._checked(self._shell.exit_code(result), command)
        elif not edits.only:
            self._other("shell", arguments)
        if job is None or not counts:
            self._wrote(edits.after, root)
        return counts

    def _wrote(self, files: Sequence[str], root: Path | None) -> None:
        for file in files:
            self._edit(_doc_path("fs_write", {"path": file}, root), [shown_file(file, root)])

    def _written(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> list[str]:
        """What a call of an edit tool changed, as a person knows it."""
        path = arguments.get("path")
        return [shown_file(path, root)] if isinstance(path, str) else [HELPERS_WORK]

    def _counts(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        """Whether the call is a check."""
        return is_check(name, arguments, root)

    def _other(self, name: str, arguments: Mapping[str, Any]) -> bool:
        """A call that is neither an edit nor a check. True when it will do for one."""
        return False

    def _edit(self, doc: Path | None, files: Sequence[str]) -> None:
        if self._since_pass is not None:
            self._since_pass += [file for file in files if file not in self._since_pass]
        if not self.unchecked:
            self._docs = set()
        self.unchecked = self.edited = True
        self.shortfall = self.last = self.last_command = None
        self._shell.forget()
        self._docs = None if doc is None or self._docs is None else {*self._docs, doc}

    def _rereads(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        """Whether the call re-reads a document when only documents were edited."""
        if name != "fs_read" or not self._docs:
            return False
        return _doc_path(name, arguments, root) in self._docs

    def _checked(self, code: int | None, command: str) -> None:
        """A check ran and ended with *code*, or has not ended (None) (TD-5502).

        The latest to end counts: tests that fail after a build that passed
        leave the edit unchecked again. One that has not ended says nothing
        yet, so a dev server started after the tests passed takes nothing back.
        """
        if code is None:
            if self.unchecked:
                self.shortfall = NOT_ENDED
            return
        self.ended += 1
        self.last = "passed" if code == 0 else "failed"
        self.last_command = shown_command(command)
        if code == 0:
            self.unchecked = False
            self.shortfall = None
            self._since_pass = []
        else:
            self.unchecked = self.edited
            self.shortfall = f"exited with code {code}"
            # Only a check that runs answers this one: re-reading a document
            # edited before it says nothing about why it failed. An edit to
            # something else (None) still counts: that needs a real check.
            if self._docs is not None:
                self._docs = set()


#: The tools that look at the work, and what they say of a path that is not there.
_LOOKS = frozenset({"fs_read", "fs_list", "fs_grep"})
_LOOKED_FOR = frozenset({"read_failed", "list_failed", "search_failed"})


class StepChecks(WorkChecks):
    """The same for a step of the list, where to read, list or search is a check too:
    ``tar`` made the archive and ``ls`` shows it, with nothing there to run. What a
    look shows is for the model to say; a check that failed it does not answer."""

    def track(
        self, ran: Sequence[tuple[str, Mapping[str, Any], ToolResult]], root: Path | None
    ) -> bool:
        # The file is not there: that checks no step, but the model may go on and write it.
        missed = any(r.error_code in _LOOKED_FOR and r.name in _LOOKS for _, _, r in ran)
        return super().track(ran, root) or missed

    def _ran(self, arguments: Mapping[str, Any], result: ToolResult, root: Path | None) -> bool:
        if super()._ran(arguments, result, root):
            return True
        return shell_edits(_command("shell", arguments), root).looked and self._looked()

    def _other(self, name: str, arguments: Mapping[str, Any]) -> bool:
        return name in _LOOKS and self._looked()

    def _looked(self) -> bool:
        if self.last != "failed":
            self.unchecked = False
            self.shortfall = None
        return True


def _command(name: str, arguments: Mapping[str, Any]) -> str:
    """The check's command line, or the tool's name."""
    command = arguments.get("command")
    return command if name == "shell" and isinstance(command, str) else name


def shown_command(command: str) -> str:
    """The check as a person knows it, on one line."""
    line = " ".join(command.split())
    return line if len(line) <= _COMMAND_CHARS else line[: _COMMAND_CHARS - 1] + "…"
