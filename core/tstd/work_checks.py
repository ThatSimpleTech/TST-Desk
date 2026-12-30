"""Whether a check passed after the last edit (TD-5481, TD-5502, TD-5521).

The goal's item question rests on it (``step_checks.py``, where a look counts
as well), and so does how a job ends (``job_checks.py``, ``turn_outcome.py``):
one reading of the same calls for both. An exit code that the command printed
itself (``npm test; echo "exit=$?"``) is the check's own, in both
(:func:`own_code`).

A check is :func:`is_check`: a command off the read-only list, or
a browser or desktop tool. When every edit since the last check was to a
document, re-reading one of them is the check. For a step of the list a look at the
work is one too (``step_checks.py``); how the job ends asks for more.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .autonomy.dod import shell_exit_code
from .check_commands import CheckName, printed_code, read_line
from .file_changes import WRITES, FileChanges, resolved
from .look_only import looks_only
from .no_page import says_no_page
from .page_checks import CHECK, PageChecks, acts_in_page
from .scratch import SCRATCH_PARTS
from .shell_edits import ShellEdits, changes_files, shell_edits
from .shell_jobs import JOB_READERS, NEW_OUTPUT, ShellJob
from .shell_read_only import READ_ONLY_ENTRIES
from .shell_read_only import match as read_only_match
from .turn_seal import CUT_CODE
from .worker_jobs import STOPPED_CODE

if TYPE_CHECKING:
    from .protocol import ToolResult as ToolResultEvent
    from .session import Session
    from .tools.results import ToolResult

    #: A tool call that ran: its name, its arguments and what it returned.
    Run = tuple[str, Mapping[str, Any], ToolResult]

#: Tools whose call changes the work. ``shell`` is a change unless the
#: fixed read-only list (TD-5103) covers the whole command line, or every
#: command of it only looks (:mod:`tstd.look_only`).
CHANGING_TOOLS = frozenset({"fs_write", "fs_edit", "delegate", "workflow"})

#: Tools that click, type or start something where the app sees no file change.
_ACTS_ON_SCREEN = frozenset(
    {
        *("browser_click", "browser_type", "browser_pick", "browser_sign_in"),
        *("desktop_act", "desktop_click", "desktop_type", "desktop_press_keys", "desktop_launch"),
    }
)

#: The fixed read-only list as the matcher takes it.
_READ_ONLY = frozenset(READ_ONLY_ENTRIES)


def acts_on_screen(name: str, arguments: Mapping[str, Any]) -> bool:
    """Whether the call clicks, types or starts something where the app sees no file change."""
    return name in _ACTS_ON_SCREEN or (name == CHECK and acts_in_page(arguments))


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


def plainly_checks(name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
    """True for a command that runs tests, a build or a lint, and changes no file besides."""
    command = arguments.get("command")
    if name != "shell" or not isinstance(command, str) or changes_files(command, root):
        return False
    line = read_line(command, root)
    return line is not None and line.names <= line.plain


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
    if name not in WRITES or root is None or not isinstance(path, str):
        return True
    target = os.path.normpath(os.path.join(root, path))
    scratch = os.path.normpath(os.path.join(root, *SCRATCH_PARTS))
    try:
        return os.path.commonpath([target, scratch]) != scratch
    except ValueError:  # another drive
        return True


def changed_files(
    name: str, arguments: Mapping[str, Any], root: Path | None, batch: FileChanges | None = None
) -> frozenset[str]:
    """The files of the work that the call writes or removes, as far as it names them.
    *batch* has read the calls that just ran."""
    if name == "shell":
        edits = (batch or FileChanges()).says(str(arguments.get("command") or ""), root)
        files = [*edits.before, *edits.after, *edits.removed]
    else:
        written = name in WRITES and changes_the_work(name, arguments, root)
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


def shows_the_work(name: str, result: ToolResult) -> bool:
    """Whether what a check gave back says anything of the work. Where the browser has only
    the server's error page, or a blank one whose script broke, it doesn't (TD-5591)."""
    return not (name.startswith("browser_") and says_no_page(result.output))


_STDOUT, _STDERR = "\n\u2500\u2500 stdout \u2500\u2500\n", "\n\u2500\u2500 stderr \u2500\u2500"


def printed_part(output: str) -> str:
    """What a shell result shows of the command's own output, without its errors.

    A background job has one text for both. "" when the command printed the line
    that parts them itself: nobody can tell where its output ends.
    """
    text = output.partition(_STDOUT)[2] or output
    return "" if text.count(_STDERR) > 1 else text.partition(_STDERR)[0]


def own_code(command: str, code: int | None, output: str) -> tuple[str, int | None]:
    """*command* and the exit code that is its own: the one it printed last, when it did.

    Else both as they are. *output* is the result of the call that ended with *code*.
    """
    told = printed_code(command, printed_part(output)) if code == 0 else None
    return told or (command, code)


#: The job a shell result says it started, or moved the command to (TD-5137).
_JOB_STARTED = re.compile(r"\bbackground job (job-\d+)\b")


#: How a read says that a job has ended. A wait for a file too says first how that stands.
_JOB_ENDED = re.compile(r"^(job-\d+): exited with code (-?\d+)$", re.M)


def read_of(job: ShellJob) -> Run:
    """The call that would read *job* to its end, for one that nobody read."""
    from .tools.results import ToolResult  # here: tools -> work_checks would cycle

    result = ToolResult("", "shell_job_output", "success", job.as_read())
    return "shell_job_output", {"job_id": job.job_id}, result


class ShellChecks:
    """How shell checks ended, also those that run as background jobs (TD-5502).

    The dispatcher calls a command that exits with 1 a success: it ran. What it
    says of the work is in its exit code, which a job only has later.
    """

    def __init__(self, session: Session) -> None:
        self._session = session
        self._jobs: set[str] = set()
        # Those of them that were read to their end.
        self._read: set[str] = set()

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
        return name in JOB_READERS and arguments.get("job_id") in self._jobs

    def job_exit_code(self, arguments: Mapping[str, Any], result: ToolResult) -> int | None:
        """The exit code of the job :meth:`reads` found, or None while it runs.

        A restart forgets the job; what the call returned still says how it ended.
        """
        job_id = str(arguments["job_id"])
        job = self._session.shell_jobs.get(job_id)
        if job is None:
            said = _JOB_ENDED.findall(result.output.partition(NEW_OUTPUT)[0])
            return next((int(code) for name, code in said if name == job_id), None)
        if job.exit_code is not None:
            self._read.add(job.job_id)
        return job.exit_code

    def ended(self, root: Path | None, also: Collection[str] = ()) -> list[ShellJob]:
        """The tests, builds and the like among them, and among the jobs *also*, that ended by
        themselves and that nobody read (TD-5602). Nobody has to: their exit codes are known.
        What else ran, such as a server that somebody killed, says nothing of the work."""
        jobs = map(self._session.shell_jobs.get, (self._jobs | set(also)) - self._read)
        ended = [job for job in jobs if job is not None and job.status == "exited"]
        lines = {job.job_id: read_line(job.command, root) for job in ended}
        ended = [job for job in ended if (line := lines[job.job_id]) and line.plain]
        return sorted(ended, key=lambda job: job.ended_at or 0)

    def unread(self) -> set[str]:
        """The checks begun as jobs that still run, or whose end nobody has read."""
        jobs = {job: self._session.shell_jobs.get(job) for job in self._jobs - self._read}
        return {k for k, job in jobs.items() if job and job.status in ("running", "exited")}


#: Calls that edit the work, so a check has to run again after them.
EDIT_TOOLS = CHANGING_TOOLS

#: Writing whose check is a re-read against the request (TD-5481), also for how
#: the job ends. Not HTML: a page is visual, so its check there is a screenshot.
DOC_SUFFIXES = frozenset({".md", ".markdown", ".txt", ".rst", ".adoc", ".tex", ".org"})

#: How a check that runs as a background job fell short so far.
NOT_ENDED = "has not finished"

_COMMAND_CHARS = 200


#: How many changed files are named before the rest are counted.
_FILES_NAMED = 5
#: Stands for the files of a helper that named none.
HELPERS_WORK = "the work of a helper"

#: The error code of a call the goal gate sent back unrun.
GATE_CODE = "goal_gate"


def took_effect(result: ToolResult | ToolResultEvent) -> bool:
    """Whether the call did something: it succeeded, or it is a helper that was
    cut off, whose edits so far are in the files (TD-5501), or a restart cut it (TD-5587)."""
    return result.status == "success" or result.error_code in (STOPPED_CODE, CUT_CODE)


def _file_of(arguments: Mapping[str, Any], root: Path | None) -> Path | None:
    """The file a file tool call names, resolved, or None."""
    path = arguments.get("path")
    return resolved(path, root) if isinstance(path, str) else None


def _is_document(file: Path | None) -> bool:
    return file is not None and file.suffix.lower() in DOC_SUFFIXES


class WorkChecks:
    """The turn's edits and checks, in the order they ran."""

    def __init__(self, session: Session, files: FileChanges | None = None) -> None:
        # What the turn's calls did to files; with nothing read, their words decide.
        self.files = files or FileChanges()
        self.edited = False
        #: How often the work was edited.
        self.edits = 0
        # An edit ran and no check has passed since.
        self.unchecked = False
        # How the check that ran since that edit fell short, as the notes say
        # it, or None when none ran (TD-5502).
        self.shortfall: str | None = None
        # The last check to end since the last edit, and the command it ran.
        self.last: Literal["passed", "failed"] | None = None
        self.last_command: str | None = None
        # The same as it was given, and not cut or on one line for a person.
        self.last_line: str | None = None
        # How many checks have ended this turn, whatever came of them.
        self.ended = 0
        # What was edited since a check last passed, in that order; None until one has.
        self._since_pass: dict[str, None] | None = None
        # The background jobs that are checks begun since the last edit.
        self._shell = ShellChecks(session)
        self._commands: dict[str, str] = {}
        # The documents the latest edits since a check wrote, or None when
        # one was not a document: re-reading one of them is their check.
        self._docs: set[Path] | None = set()
        # What the call being taken in printed.
        self._output = ""
        self._pages = PageChecks()

    @property
    def changed_since_pass(self) -> str | None:
        """The files edited after the last check that passed, or None when there are none."""
        return named_files(list(self._since_pass or ()), _COMMAND_CHARS)

    def track(self, ran: Sequence[Run], root: Path | None) -> bool:
        """Take in the calls that *ran*, and before them the checks that ended in the background
        meanwhile; True when a check was among them."""
        checked = False
        for call in (*self.unread_ends(ran, root), *ran):  # in the order they ran (TD-5500)
            checked = self._take_in(call, root) or checked
        return checked

    def unread_ends(self, ran: Sequence[Run], root: Path | None) -> list[Run]:
        """The checks that ended in the background and that nobody read, nor one of the calls
        that *ran*, as if somebody had (TD-5602)."""
        read = {arguments.get("job_id") for name, arguments, _ in ran if name in JOB_READERS}
        ended = self._shell.ended(root, self._begun_before())
        return [read_of(job) for job in ended if job.job_id not in read]

    def _begun_before(self) -> Collection[str]:
        """Checks that still run and that began before the last edit, or in another turn."""
        return ()

    def _take_in(self, call: Run, root: Path | None) -> bool:
        """Take in a call that ran; True when it was a check."""
        name, arguments, result = call
        self._output = result.output
        if not took_effect(result):
            return False
        if name in EDIT_TOOLS:
            self._wrote_with(name, arguments, root)
        elif name == "shell":
            return self._ran(arguments, result, root)
        elif self._counts(name, arguments, root):
            how = result.check_code or 0
            # A look that shows nothing has opened its page all the same.
            by = self._pages.name(name, arguments, how, root)
            if shows_the_work(name, result):
                self._checked(how, by)
                return True
        elif self._shell.reads(name, arguments):
            command = self._commands.get(str(arguments["job_id"]), name)
            code = self._shell.job_exit_code(arguments, result)
            edits = self.files.by_job(arguments, command, root)
            self._ended(code, command, edits, root)
            self._wrote(edits.after if code is not None else self.files.unsaid(arguments), root)
            return code is not None  # read to its end
        elif self._rereads(name, arguments, root):
            self._checked(0, name)
            return True
        return False

    def _wrote_with(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> None:
        """A file tool, a helper or a workflow ran."""
        if not changes_the_work(name, arguments, root):
            return  # a check script in the scratch folder leaves the last check standing
        self._wrote(self.files.unsaid(arguments), root)
        file = _file_of(arguments, root) if name in WRITES else None
        if file is None or self.files.by_tool(str(file), root):
            self._edit(file, self._written(name, arguments, root))
        else:
            self._written_again(file)

    def _written(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> list[str]:
        """What a call of an edit tool changed, as a person knows it."""
        path = arguments.get("path")
        return [shown_file(path, root)] if isinstance(path, str) else [HELPERS_WORK]

    def _ran(self, arguments: Mapping[str, Any], result: ToolResult, root: Path | None) -> bool:
        """A command ran: what it edited, and True when it was a check too."""
        command = _command("shell", arguments)
        job = self._shell.started(result)
        if job is None:
            edits = self.files.by_command(command, root)
        else:  # it goes on: the files may still be as they were
            edits = shell_edits(command, root)
            self._wrote(self.files.unsaid(arguments), root)
        counts = self._counts("shell", arguments, root) and not edits.only
        if counts:
            if job is not None:
                self._commands[job] = command
            self._ended(self._shell.exit_code(result), command, edits, root)
        elif edits.changes:
            self._files_changed()
        if job is None or not counts:
            self._wrote(edits.after, root, edits.untouched)
        return counts

    def _ended(self, code: int | None, command: str, edits: ShellEdits, root: Path | None) -> None:
        """A check ended with *code*, or goes on (None), among what its command line *edits*."""
        self._wrote(edits.before, root)
        if edits.changes_first:
            self._files_changed()
        since = self._since_pass
        self._checked(code, command)
        if edits.by_script:
            self._since_pass = since  # it ran to write them, and checked nothing before that
        if edits.changes:
            self._files_changed(edits.untouched)

    def _wrote(
        self, files: Sequence[str], root: Path | None, untouched: frozenset[CheckName] = frozenset()
    ) -> None:
        for file in files:
            _, where = self.files.where(file, root)
            self._edit(where, [shown_file(file, root)], untouched)

    def _counts(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        """Whether the call is a check."""
        return is_check(name, arguments, root)

    def _files_changed(self, untouched: frozenset[CheckName] = frozenset()) -> None:
        """What ran before says nothing any more, *untouched* aside."""

    def _edit(
        self,
        file: Path | None,
        names: Sequence[str],
        untouched: frozenset[CheckName] = frozenset(),
    ) -> None:
        """The work changed: *file*, or nobody knows what. A person knows it by *names*."""
        if self._since_pass is not None:
            self._since_pass.update(dict.fromkeys(names))
        if not self.unchecked:
            self._docs = set()
        self.unchecked = self.edited = True
        self.edits += 1
        self.shortfall = self.last = self.last_command = self.last_line = None
        self._shell.forget()
        if file is None or self._docs is None or not _is_document(file):
            self._docs = None
        else:
            self._docs.add(file)
        self._files_changed(untouched)

    def _written_again(self, file: Path) -> None:
        """A file tool wrote *file* as it was: what passed still says how the work is."""
        self.edited = True
        self.unchecked = self.last != "passed"

    @property
    def passed_as_it_is(self) -> bool:
        """Whether a check passed on the work as it is."""
        return self.last == "passed" and not (self.unchecked or self._since_pass)

    def holds_again(self) -> None:
        """The work is again what it was when a check had passed on it (TD-5594)."""
        self.unchecked, self.shortfall, self.last = False, None, "passed"
        self._since_pass = {}

    def _rereads(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        """Whether the call re-reads a document when only documents were edited."""
        if name != "fs_read" or not self._docs:
            return False
        return _file_of(arguments, root) in self._docs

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
        self.last_command, self.last_line = shown_command(command), command
        if code == 0:
            self.unchecked = False
            self.shortfall = None
            self._since_pass = {}
        else:
            self.unchecked = self.edited
            self.shortfall = f"exited with code {code}"
            # Only a check that runs answers this one: re-reading a document
            # edited before it says nothing about why it failed. An edit to
            # something else (None) still counts: that needs a real check.
            if self._docs is not None:
                self._docs = set()


def named_files(files: Sequence[str], chars: int, most: int = _FILES_NAMED) -> str | None:
    """The first *most* of *files* by name and the rest by number, in *chars* at most."""
    if not files:
        return None
    for shown in range(min(len(files), most), 0, -1):
        more = f" and {len(files) - shown} more" if len(files) > shown else ""
        text = ", ".join(files[:shown]) + more
        if len(text) <= chars:
            return text
    return f"…{text[1 - chars :]}"


def _command(name: str, arguments: Mapping[str, Any]) -> str:
    """The check's command line, or the tool's name."""
    command = arguments.get("command")
    return command if name == "shell" and isinstance(command, str) else name


def shown_command(command: str) -> str:
    """The check as a person knows it, on one line."""
    line = " ".join(command.split())
    return line if len(line) <= _COMMAND_CHARS else line[: _COMMAND_CHARS - 1] + "…"
