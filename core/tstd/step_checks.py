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

A step goes back once for each change (``goal_steps.py``), so the changes are counted
here: an edit that took effect, a helper, and a check that ended differently.

How the job ends asks for more (``job_checks.py``): a look is no check there.
"""

from __future__ import annotations

import glob
import hashlib
import os
import re
from collections.abc import Callable, Iterator, Mapping, Sequence, Set
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .autonomy.dod import shell_exit_code
from .check_commands import read_line
from .look_only import looks_only
from .shell_edits import shell_edits
from .work_checks import WorkChecks, changed_files, changes_the_work, took_effect

if TYPE_CHECKING:
    from .session import Session
    from .tools.results import ToolResult

#: The file tools that look at the work, and what they say of a path that is not there.
_LOOKS = frozenset({"fs_read", "fs_list", "fs_grep"})
_NOT_THERE = frozenset({"read_failed", "list_failed", "search_failed"})
_NOTHING = ("(no matches)", "(no lines in range)")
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
#: Files up to this size are read to see whether an edit changed them.
_READ_BYTES = 1_000_000


class StepChecks(WorkChecks):
    """The turn's edits, checks and looks, and how often something changed."""

    def __init__(self, session: Session) -> None:
        super().__init__(session)
        #: How often the work changed, or a check ended differently than before.
        self.changes = 0
        #: How many tests, builds and the like passed.
        self.passes = 0
        self._root: Path | None = None
        # What the call being taken in edits, and whether that is all of it; then what
        # was edited since the last check, None when nobody knows, and the folders
        # that hold it.
        self._files: frozenset[str] = frozenset()
        self._known = False
        self._same = False  # it is known that they hold what they held before
        self._edited_files: frozenset[str] | None = frozenset()
        self._above: frozenset[str] = frozenset()
        # What each file held after its last edit, and how each command ended since.
        self._held: dict[str, object] = {}
        self._ended: dict[str, bool] = {}

    def track(
        self, ran: Sequence[tuple[str, Mapping[str, Any], ToolResult]], root: Path | None
    ) -> bool:
        """Take in the calls that *ran*; True when one of them ends the wait for a check."""
        self._root, seen = root, False
        for call in ran:
            if took_effect(call[2]):
                self._take_edits(call[0], call[1])
            seen = super().track([call], root) or self._look(*call) or seen
        return seen

    def _take_edits(self, name: str, arguments: Mapping[str, Any]) -> None:
        """Count the call as a change, unless its files hold what they held before."""
        files = changed_files(name, arguments, self._root)
        self._files = frozenset(path for file in files for path in _paths(file))
        command = str(arguments.get("command") or "") if name == "shell" else ""
        # The project's folder stands for files in it that no word names: `patch -p1`.
        self._known = bool(files) and not (
            shell_edits(command, self._root).unnamed
            or self._full(".") in files
            or any(map(_UNREADABLE.search, self._files))
        )
        # A folder, or a file too large to read, is known by the call that wrote it.
        call = (name, str(arguments))
        held = {file: _content(file) or call for file in self._files}
        same = bool(held) and all(self._held.get(file) == now for file, now in held.items())
        self._same = same and call not in held.values()
        if not same and (files or changes_the_work(name, arguments, self._root)):
            self.changes += 1
            self._ended.clear()
        self._held |= held

    def _edit(self, doc: Path | None, files: Sequence[str]) -> None:
        before = self._edited_files if self.unchecked else frozenset()
        self._edited_files = before | self._files if self._known and before is not None else None
        self._above = frozenset(up for file in self._edited_files or () for up in _folders(file))
        fell = self.shortfall, self.last, self.last_command
        super()._edit(doc, files)
        if self._same and fell[1] == "failed":  # what failed still does: a look won't do
            self.shortfall, self.last, self.last_command = fell

    def _counts(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        """A command that only looks is a look, also one off the read-only list:
        ``ls backup 2>&1``. ``diff`` compares, so it is a check."""
        command = str(arguments.get("command") or "")
        looks = name == "shell" and looks_only(command) and read_line(command, root) is None
        return super()._counts(name, arguments, root) and not looks

    def _rereads(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        return False  # it is one of the looks

    def _checked(self, code: int | None, command: str) -> None:
        super()._checked(code, command)
        if code is None:
            return
        line, passed = read_line(command, self._root), code == 0
        self.passes += line is not None and bool(line.read(code).passed)
        # Compared with its own last run: tests that fail and a `date` that works,
        # one after the other, change nothing.
        command = " ".join(command.split())
        before = self._ended.get(command)
        self.changes += passed not in self._ended.values() if before is None else before != passed
        self._ended[command] = passed

    def _look(self, name: str, arguments: Mapping[str, Any], result: ToolResult) -> bool:
        """Take in a call that may look at the work; True when it ends the wait."""
        by_tool = name in _LOOKS
        if by_tool and (took_effect(result) or result.error_code in _NOT_THERE):
            places: Sequence[str] = [str(arguments.get("path") or ".")]
            found = took_effect(result) and not result.output.startswith(_NOTHING)
        elif name == "shell" and took_effect(result):
            edits = shell_edits(str(arguments.get("command") or ""), self._root)
            places, code = edits.looks, shell_exit_code(result.output)
            if code is None:
                return False  # it goes on
            if self._since is None and edits.looked:
                places = places or (".",)
            printed = _PRINTED_NOTHING.search(result.output) is None
            found = code == 0 and (printed or edits.quiet)
        else:
            return False
        named = [path for place in places for path in _paths(self._full(place))]
        there = [
            path
            for path in named
            if (by_tool and found) or _UNREADABLE.search(path) or os.path.exists(path)
        ]
        at = [path for path in there if self._was_edited(path)]
        if not named or (there and not at):
            return False
        if self.unchecked and self.last != "failed":
            if found and any(self._shows(path, result.output) for path in at):
                self.unchecked, self.shortfall = False, None
            else:
                self.shortfall = self.shortfall or SHOWED_NOTHING
        return True

    def _shows(self, path: str, output: str) -> bool:
        """Whether a look at *path* that printed *output* shows something of what was
        edited: where it names files of a folder, one of those has to be among them."""
        if self._since is None or path not in self._above:
            return True
        within = partial(_within, path, {path, os.path.realpath(self._root or path)})
        named = {file for line in set(output.splitlines()) for file in _named(line, within)}
        return any(map(self._was_edited, named)) if named else _CLEAN not in output

    def _full(self, place: str) -> str:
        return os.path.normpath(os.path.join(self._root or "", os.path.expanduser(place)))

    @property
    def _since(self) -> frozenset[str] | None:
        """The files edited since the last check; None where any look will do, as nobody
        knows them or there are none."""
        return self._edited_files if self.unchecked else None

    def _was_edited(self, path: str) -> bool:
        """Whether *path* was edited since the last check, holds what was, or lies in it."""
        files = self._since
        if files is None or _UNREADABLE.search(path):
            return True
        # Not each file with each: a pattern can name thousands.
        return path in files or path in self._above or any(up in files for up in _folders(path))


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


def _content(file: str) -> str | None:
    """What *file* holds, in short; None when it is no file, or a large one."""
    try:
        if not os.path.isfile(file) or os.path.getsize(file) > _READ_BYTES:
            return None
        return hashlib.sha256(Path(file).read_bytes()).hexdigest()
    except OSError:
        return None
