"""What a finished step of the list rests on: a check, or a look at what was edited (TD-5521).

:class:`~tstd.work_checks.WorkChecks` reads which calls check the work. For a step a
look is a check too: ``tar`` made the archive and ``ls`` shows it, with nothing there
to run. It has to succeed, after the last edit, and to be at a file that was edited
since the last check or at a folder that holds one. Where nobody knows the files (a
helper, ``$OUT``, ``git pull``), any look will do, also one that names no file: ``git
log``. A check that failed it does not answer.

A look that shows nothing of the change is no check: the file is not there, the search
has no match, or only in other files. But the model has looked, so it may go on and
write what is missing.

A look that prints its exit code after it (``cat page.html; echo "exit=$?"``) is that
look, and a check that does is that check, with that code. No look stands in for a test
or a build that still runs in the background.

A step goes back once for each change (``goal_steps.py``), so the changes are counted
here: an edit after which the files are not as before (:mod:`tstd.file_changes`), a
helper, a workflow, and a check that ended differently. Each check is compared with its
own last run: a test that fails and a ``date`` that works, one after the other, change
nothing.

How the job ends asks for more (``job_checks.py``): a look is no check there.
"""

from __future__ import annotations

import glob
import os
import re
from collections.abc import Callable, Iterator, Mapping, Sequence, Set
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .autonomy.dod import shell_exit_code
from .check_commands import CheckLine, CheckName, read_line
from .file_changes import FileChanges
from .line_codes import read_run
from .look_only import looks_only
from .shell_edits import shell_edits
from .work_checks import (
    ShellChecks,
    WorkChecks,
    changed_files,
    is_check,
    named_files,
    own_code,
    shown_file,
    took_effect,
)

if TYPE_CHECKING:
    from .session import Session
    from .tools.results import ToolResult

#: The file tools that look at the work, and what they say of a path that is not there.
LOOKS = frozenset({"fs_read", "fs_list", "fs_grep"})
_NOT_THERE = frozenset({"read_failed", "list_failed", "search_failed"})
_NOTHING = ("(no matches)", "(no lines in range)")
#: How git writes a name with other letters than those of English ("p\303\241gina.html"),
#: and a path too long for ``git diff --stat`` (".../pages/index.html").
_QUOTED_BY_GIT = re.compile(r'"((?:[^"\\\n]|\\.)*\\[0-3][0-7]{2}(?:[^"\\\n]|\\.)*)"')
_OCTAL = re.compile(r"\\([0-3][0-7]{2})")
_CUT_BY_GIT = re.compile(r"^\s*\.\.\./(\S.*?)\s+\|", re.MULTILINE)
#: What git says of a folder in which nothing changed.
_CLEAN = "working tree clean"

#: How a look fell short.
SHOWED_NOTHING = "showed nothing of the change"

_PRINTED_NOTHING = re.compile(r"── stdout ──\s*(\(empty\)\s*)?(── stderr ──|\Z)")
#: A name that only the shell can read.
_UNREADABLE = re.compile(r"[$`{]")
#: What stands between two names of a line, and where in it a name can begin.
_BETWEEN = re.compile(r"\s(?:\||->|=>)\s")
_BEGINS = re.compile(r"^\s*|[\s\"']+")
_LONGEST_PATH = 4096
#: How much of a note names the edited files.
_FILES_CHARS = 120
#: Files up to this size are read to see whether an edit changed them.
_READ_BYTES = 1_000_000

#: The end of a line that printed its exit code, as ``own_code`` writes it.
_EXIT = re.compile(r"[;\s]*exit \$\S+\Z")

#: What a restart in the middle of the turn keeps, besides the files and the checks.
_PLACE = (
    *("changes", "passes", "edited", "unchecked"),
    *("shortfall", "last", "last_command", "ended"),
)


class StepChecks(WorkChecks):
    """The turn's edits, checks and looks, and how often something changed."""

    def __init__(self, session: Session, files: FileChanges | None = None) -> None:
        super().__init__(session, files)
        #: How often the work changed, or a check ended differently than before.
        self.changes = 0
        #: How many tests, builds and the like passed.
        self.passes = 0
        #: A check, and not only a look, was among the calls tracked last.
        self.ran_check = False
        #: Among them all so far was looked at, and only files that are new came after that.
        self.went_on = False
        self._root: Path | None = None
        # What the call being taken in edits, and whether that is all of it; then what
        # was edited since the last check, None when nobody knows, and the folders
        # that hold it.
        self._call_files: frozenset[str] = frozenset()
        self._known = False
        self._same = False  # they hold what they held before
        self._seen = False  # and what that is was read
        self._touched = False  # they are in _files
        self._files: frozenset[str] | None = frozenset()
        self._above: frozenset[str] = frozenset()
        # What each file held after its last edit, and how each check that ran since the
        # last change of the files ended.
        self._held: dict[str, str] = {}
        self._passed: dict[CheckName, bool] = {}
        # The looks begun in the background since the last edit, with their commands, and what
        # those printed that still ran when they were read.
        self._looks = ShellChecks(session)
        self._look_commands: dict[str, str] = {}
        self._still_ran: dict[str, ToolResult] = {}

    def go_on_from(self, before: StepChecks) -> None:
        """Take over from an earlier turn what has changed so far, and which files it edited."""
        self.changes, self.passes = before.changes, before.passes
        self._held, self._passed = before._held, before._passed
        self.files.edited |= before.files.edited

    def place(self) -> dict[str, Any]:
        """What is known of the work, for the chat's row. No background job outlives a restart."""
        files = self._files
        return {
            **{name: getattr(self, name) for name in _PLACE},
            "files": None if files is None else sorted(files),
            "edited_files": sorted(map(str, self.files.edited)),
            "held": self._held,
            "passed": [[list(name), passed] for name, passed in self._passed.items()],
        }

    def stand_at(self, place: Mapping[str, Any]) -> None:
        """Go on from *place* after a restart."""
        for name in _PLACE:
            setattr(self, name, place.get(name, getattr(self, name)))
        files = place.get("files", ())
        self._now_edited(None if files is None else frozenset(files))
        self.files.edited = set(map(Path, place.get("edited_files", ())))
        self._held = dict(place.get("held", {}))
        self._passed = {tuple(name): passed for name, passed in place.get("passed", ())}

    def track(
        self, ran: Sequence[tuple[str, Mapping[str, Any], ToolResult]], root: Path | None
    ) -> bool:
        """Take in the calls that *ran*; True when one of them ends the wait for a check."""
        self._root, self.ran_check = root, False
        seen, looked, self.went_on = self.late_looks(), False, False
        ran = [*self.unread_ends(ran, root), *ran]
        for call in (_without_echo(*each, root) for each in ran):
            had = frozenset(self._held)
            if took_effect(call[2]):
                self._take_edits(call[0], call[1])
            edits, open_before = self.edits, self.unchecked
            checked = self._take_in(call, root)
            if self.edits != edits:
                self._looks.forget()  # they show the work as it was
                self._still_ran.clear()
                new = self._known and had.isdisjoint(self._call_files)
                self.went_on = new and (self.went_on or (looked and not open_before))
            if checked:
                self.ran_check = looked = True
                continue
            if self._call_files and took_effect(call[2]) and self.edits == edits:
                self._needs_a_look()  # it was to edit them, and they are as they were
            if self._look(*call):
                seen = looked = True
        return seen or self.ran_check

    def _take_edits(self, name: str, arguments: Mapping[str, Any]) -> None:
        """Which files the call edits, and whether they hold what they held before."""
        files = changed_files(name, arguments, self._root, self.files)
        self._call_files = frozenset(path for file in files for path in _paths(file))
        command = str(arguments.get("command") or "") if name == "shell" else ""
        # The project's folder stands for files in it that no word names: `patch -p1`.
        self._known = bool(files) and not (
            self.files.says(command, self._root).unnamed
            or self._full(".") in files
            or any(map(_UNREADABLE.search, self._call_files))
        )
        # A folder, or a file too large to read, is known by the call that wrote it.
        call = f"{name} {arguments}"
        held = {file: self._content(file) or call for file in self._call_files}
        self._same = bool(held) and all(
            self._held.get(file) == now and not self.files.changed(Path(file))
            for file, now in held.items()
        )
        self._seen = self._same and call not in held.values()
        self._touched = False
        self._held |= held

    def _content(self, file: str) -> str | None:
        """What *file* holds, in short; None when it is no file, or a large one."""
        try:
            if not os.path.isfile(file) or os.path.getsize(file) > _READ_BYTES:
                return None
            return self.files.holds(Path(file))
        except OSError:
            return None

    def _files_changed(self, untouched: frozenset[CheckName] = frozenset()) -> None:
        if not self._same:
            self.changes += 1
            self._passed = {name: ok for name, ok in self._passed.items() if name in untouched}

    def _edit(
        self,
        file: Path | None,
        names: Sequence[str],
        untouched: frozenset[CheckName] = frozenset(),
    ) -> None:
        self._touch()
        fell = self.shortfall, self.last, self.last_command, self.last_line
        super()._edit(file, names, untouched)
        if self._seen and fell[1] == "failed":  # what failed still does: a look won't do
            self.shortfall, self.last, self.last_command, self.last_line = fell

    def _written_again(self, file: Path) -> None:
        self._needs_a_look()

    def _needs_a_look(self) -> None:
        """Nothing changed, and the step still needs its look."""
        self._touch()
        self.unchecked = self.edited = True

    def _touch(self) -> None:
        if self._touched and self.unchecked:
            return  # once for all files of the call: a pattern can name thousands
        self._touched = True
        before = self._files if self.unchecked else frozenset()
        self._now_edited(before | self._call_files if self._known and before is not None else None)

    def _now_edited(self, files: frozenset[str] | None) -> None:
        self._files = files
        self._above = frozenset(up for file in files or () for up in _folders(file))

    def _counts(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        """A command that only looks is a look, also one off the read-only list:
        ``ls backup 2>&1``. ``diff`` compares, so it is a check."""
        command = str(arguments.get("command") or "")
        looks = name == "shell" and looks_only(command) and read_line(command, root) is None
        return super()._counts(name, arguments, root) and not looks

    def _rereads(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        return False  # it is one of the looks

    def _checked(self, code: int | None, command: str) -> None:
        line, code = read_run(command, code, self._output, self._root)
        if line is None or code is None:  # `date` and `mkdir` say nothing of the work
            super()._checked(code, command)
            return
        said, ended = line.read(code), code
        if said.failed:  # behind a pipe, on a line that ended with 0
            ended = said.failed_with(code)
        elif line.told is not None and said.passed >= line.plain:
            ended = 0  # `npm test | tail; grep -c TODO a.js`, whose code is `grep`'s
        super()._checked(ended, command)
        self.passes += bool(said.passed)
        self.changes += self._news(code, line)

    def _news(self, code: int, line: CheckLine) -> bool:
        """Whether a check ended differently than its last run.

        The first run of one is news when none has ended that way since the last change:
        the first check is, and the first that fails after others passed.
        """
        said = line.read(code)
        ended = dict.fromkeys(said.passed, True) | dict.fromkeys(said.failed, False)
        for name in line.names - ended.keys():  # the code is not its own
            ended[name] = self._passed.get(name, code == 0)
        news = any(
            self._passed[name] != passed
            if name in self._passed
            else passed not in self._passed.values()
            for name, passed in ended.items()
        )
        self._passed |= ended
        return news

    @property
    def names_since(self) -> str | None:
        """Those files as a person knows them."""
        root = self._root.resolve() if self._root is not None else None
        files = sorted(shown_file(file, root) for file in self._since or ())
        return named_files(files, _FILES_CHARS)

    @property
    def waits(self) -> bool:
        """Whether a test or a build begun in the background since the last edit still runs,
        or ended and nobody read how."""
        lines = [read_line(command, self._root) for command in self.unread]
        return any(line is not None and line.plain for line in lines)

    @property
    def unread(self) -> list[str]:
        """The commands begun in the background since then whose end nobody read."""
        return [self._commands.get(job, "") for job in self._shell.unread()]

    def _look(self, name: str, arguments: Mapping[str, Any], result: ToolResult) -> bool:
        """Take in a call that may look at the work; True when it ends the wait."""
        by_tool = name in LOOKS
        if by_tool and (took_effect(result) or result.error_code in _NOT_THERE):
            places: Sequence[str] = [str(arguments.get("path") or ".")]
            found = took_effect(result) and not result.output.startswith(_NOTHING)
            if not took_effect(result) and os.path.exists(self._full(places[0])):
                return False  # it is there, and could not be read
        elif name == "shell" and took_effect(result):
            command, code = str(arguments.get("command") or ""), self._looks.exit_code(result)
            if code is None:
                if job := self._looks.started(result):
                    self._look_commands[job] = command
                return False  # it goes on
        elif took_effect(result) and self._looks.reads(name, arguments):
            # It went to the background, and this is what it printed (TD-5580).
            job = str(arguments["job_id"])
            command, code = self._look_commands[job], self._looks.job_exit_code(arguments, result)
            if code is None:
                self._still_ran[job] = result
                return False
        else:
            return False
        if not by_tool:
            edits = shell_edits(command, self._root)
            places = edits.looks
            if self._since is None and edits.looked:
                places = places or (".",)
            printed = _PRINTED_NOTHING.search(result.output) is None
            found = code == 0 and (printed or edits.quiet)
        named = [path for place in places for path in _paths(self._full(place))]
        there = [
            path
            for path in named
            if (by_tool and found) or _UNREADABLE.search(path) or os.path.exists(path)
        ]
        at = [path for path in there if self._was_edited(path)]
        if not named or (there and not at):
            return False
        if self.unchecked and self.last != "failed" and not self.waits:
            if found and any(self._shows(path, result.output) for path in at):
                self.unchecked, self.shortfall = False, None
            else:
                self.shortfall = self.shortfall or SHOWED_NOTHING
        return True

    def late_looks(self) -> bool:
        """Take in the looks that were read while they still ran, and have ended since."""
        read, self._still_ran = self._still_ran, {}
        return any(
            [self._look("shell_job_output", {"job_id": job}, had) for job, had in read.items()]
        )

    def _shows(self, path: str, output: str) -> bool:
        """Whether a look at *path* that printed *output* shows something of what was
        edited: where it names files of a folder, one of those has to be among them."""
        if self._since is None or path not in self._above:
            return True
        within = partial(_within, path, {path, os.path.realpath(self._root or path)})
        output = _QUOTED_BY_GIT.sub(_as_written, output)
        cut = _CUT_BY_GIT.findall(output)
        if any(file.endswith(f"/{end}") for end in cut for file in self._since):
            return True
        named = {file for line in set(output.splitlines()) for file in _named(line, within)}
        return any(map(self._was_edited, named)) if named else _CLEAN not in output

    def _full(self, place: str) -> str:
        return os.path.normpath(os.path.join(self._root or "", os.path.expanduser(place)))

    @property
    def _since(self) -> frozenset[str] | None:
        """The files edited since the last check; None where any look will do, as nobody
        knows them or there are none."""
        return self._files if self.unchecked else None

    def _was_edited(self, path: str) -> bool:
        """Whether *path* was edited since the last check, holds what was, or lies in it."""
        files = self._since
        if files is None or _UNREADABLE.search(path):
            return True
        # Not each file with each: a pattern can name thousands.
        return path in files or path in self._above or any(up in files for up in _folders(path))


def _without_echo(
    name: str, arguments: Mapping[str, Any], result: ToolResult, root: Path | None
) -> tuple[str, Mapping[str, Any], ToolResult]:
    """The call as it is, or the look whose exit code an ``echo`` printed, as that look
    alone would have ended."""
    command = str(arguments.get("command"))
    if name != "shell":
        return name, arguments, result
    line, code = own_code(command, shell_exit_code(result.output), result.output)
    look = {"command": _EXIT.sub("", line)}
    if line == command or is_check(name, look, root):
        return name, arguments, result
    output = result.output.replace("exit code: 0", f"exit code: {code}", 1)
    return name, look, replace(result, output=output)


def _named(line: str, within: Callable[[str], list[str]]) -> list[str]:
    """What a *line* of output names, each name looked up *within* a folder: ``a.py:3: x``,
    a name with spaces at the end of what ``ls -l`` says, or a word of ``M a.py`` or of
    ``diff --git a/a.py b/a.py``."""
    if found := within(line.partition(":")[0].strip()):
        return found
    for said in _BETWEEN.split(line):
        said = said[-_LONGEST_PATH:].rstrip("\"' ")
        ends = (said[begin.end() :] for begin in _BEGINS.finditer(said))
        found += next(filter(None, (within(end) for end in ends if " " in end)), [])
    return found or [path for word in line.split() for path in within(word)]


def _as_written(quoted: re.Match[str]) -> str:
    """The name that git put in quotes, with its letters again."""
    letters = _OCTAL.sub(lambda code: chr(int(code[1], 8)), quoted[1])
    return letters.encode("latin-1", "replace").decode("utf-8", "replace")


def _within(folder: str, bases: Set[str], name: str) -> list[str]:
    """The file in *folder* that *name* stands for, seen from one of the *bases*."""
    spots = {
        os.path.normpath(os.path.join(base, file))
        for base in bases
        for file in (name, name.removeprefix("b/"))
    }
    there = (spot for spot in spots if spot != folder and _holds(folder, spot))
    return [path for spot in there if os.path.lexists(spot) for path in _real(spot)]


def _paths(file: str) -> list[str]:
    """The files *file* names, patterns resolved."""
    found = glob.glob(file) if glob.has_magic(file) else []
    return [path for each in found or [file] for path in _real(each)]


def _real(file: str) -> list[str]:
    """*file* with the links in its path resolved: a link is the file it points to, and
    lies where it was made."""
    folder, name = os.path.split(file)
    there = os.path.realpath(file)
    return (
        [there, os.path.join(os.path.realpath(folder), name)] if os.path.islink(file) else [there]
    )


def _folders(path: str) -> Iterator[str]:
    """The folders that *path* lies in, the nearest first."""
    while (folder := os.path.dirname(path)) != path:
        yield folder
        path = folder


def _holds(folder: str, path: str) -> bool:
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)
