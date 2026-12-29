"""What each step of the list did itself, so that another step's file does not make it old
(TD-5609).

A step sent the letters with ``./send.sh`` and looked at the mail log. Then the next step
wrote ``report.md``, and the letters counted as unchecked: the agent was asked for a check,
ran ``./send.sh`` once more, and every letter went out twice. So what runs while a step is in
progress is kept here, as far as the calls say what it was. A step stands when it

- did something that the app cannot read (a script, ``git push``, a connected service), and
  edited no file of the work;
- was looked at after that: a file or a folder was read, or another command ended with 0;
- ran no test, build, lint or type check and used no browser or desktop tool. Those check the
  files as they are, so every edit makes them old;

and when all that was edited since are documents that its result can hardly rest on: none
that the job had read, written or named by the time of that look. Code, a page, settings or
data may be what ``python app.py`` ran on: after an edit of one the app asks for a look.

This checks no edit: each still wants its own check before the step that made it is done,
and before the job is.
"""

from __future__ import annotations

import glob
import hashlib
import os
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import astuple, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .autonomy.dod import shell_exit_code
from .check_commands import read_line
from .command_runners import bare
from .look_only import looks_only, part_looks, part_shows, places_shown
from .plain_checks import given_code, known_check, plainly_a_check
from .shell_edits import line_writes
from .shell_parts import Part, parts
from .shell_scripts import with_scripts
from .work_checks import (
    DOC_SUFFIXES,
    changes_the_work,
    own_code,
    plainly_checks,
    took_effect,
)

if TYPE_CHECKING:
    from .file_changes import FileChanges
    from .protocol import TaskListItem
    from .tools.results import ToolResult

_Call = tuple[str, Mapping[str, Any], "ToolResult"]

#: Stands between a connected service (MCP) and the name of its tool.
_OF_A_SERVICE = "__"
_ON_SCREEN = ("browser_", "desktop_")
_READS = frozenset({"fs_read", "fs_list", "fs_grep", "web_fetch"})


@dataclass
class OwnWork:
    """What the calls of one step were."""

    acted: bool = False
    #: It edited the work, or ran a line that nobody can read.
    edited: bool = False
    #: It ran a test, a build or the like, or used the screen.
    tested: bool = False
    #: How many documents the job knew when the step was last looked at after it acted.
    looked: int | None = None
    #: The last thing it did that the app cannot read.
    last: str = ""


class StepActions:
    """The own work of each step, by its text on the list."""

    def __init__(self) -> None:
        self._steps: dict[str, OwnWork] = {}
        # The documents that the job read, wrote or named, and as the how many-th.
        self._met: dict[str, int] = {}
        self._root: Path | None = None

    def place(self) -> dict[str, Any]:
        """What is known, for the chat's row."""
        steps = {name: list(astuple(own)) for name, own in self._steps.items()}
        return {"steps": steps, "met": list(self._met)}

    def stand_at(self, place: Mapping[str, Any]) -> None:
        """Go on from *place* after a restart."""
        self._steps = {name: OwnWork(*own) for name, own in place.get("steps", {}).items()}
        self._met = {file: n for n, file in enumerate(place.get("met", ()))}

    def renamed(self, old: str, new: str) -> None:
        if old in self._steps:
            self._steps[new] = self._steps.pop(old)

    def stands(self, step: str, files: Collection[str] | None) -> bool:
        """Whether *step* is as it was when it was looked at, though *files* were edited since
        a check last passed. None: nobody knows which."""
        own = self._steps.get(step)
        if own is None or own.looked is None or own.edited or own.tested or files is None:
            return False
        looked = own.looked
        return all(_is_document(file) and self._met.get(file, looked) >= looked for file in files)

    def track(
        self,
        ran: Sequence[_Call],
        before: Sequence[TaskListItem],
        after: Sequence[TaskListItem],
        root: Path | None,
        files: FileChanges,
    ) -> None:
        """Take in the calls of one reply, which found the list as *before* and left it as
        *after*. What stands behind its ``task_list`` call belongs to the step this began.
        *files* saw what a script did to the files the job edited."""
        self._root = root
        lists = [k for k, (name, _, ran_so) in enumerate(ran) if _saves_list(name, ran_so)]
        split = lists[-1] if lists else len(ran)
        was, now = _in_progress(before), _in_progress(after)
        done_with = _done_with(before, after)
        for k, (name, arguments, result) in enumerate(ran):
            if not took_effect(result):
                continue
            steps = {s: self._steps.setdefault(s, OwnWork()) for s in (was if k < split else now)}
            if changes_the_work(name, arguments, root) or files.unsaid(arguments):
                for step, own in steps.items():
                    # Looked at, and done with this reply: the file is the next step's.
                    others = k < split and step in done_with and own.looked is not None
                    own.edited = own.edited or not others
            self._take(name, arguments, result, list(steps.values()))

    def _take(
        self,
        name: str,
        arguments: Mapping[str, Any],
        result: ToolResult,
        steps: Sequence[OwnWork],
    ) -> None:
        """What a call did for *steps*, its edits aside."""
        shown = result.status == "success"  # and no restart cut it off
        if name == "shell":
            self._ran(str(arguments.get("command") or ""), result, steps)
        elif _OF_A_SERVICE in name:
            self._did(steps, name, worked=shown)
        elif name.startswith(_ON_SCREEN):
            for own in steps:
                own.tested = True
        else:
            self._meet([str(arguments.get("path") or "")])
            if name in _READS and shown:
                self._look(steps)

    def _ran(self, command: str, result: ToolResult, steps: Sequence[OwnWork]) -> None:
        cut = parts(command)
        if cut is None:
            for own in steps:
                own.edited = True
            return
        line = line_writes(command, self._root)
        writes = {write.at for write in line.writes}
        self._meet(place for look in line.looks for place in look.places)
        _, code = own_code(command, shell_exit_code(result.output), result.output)
        for k, part in enumerate(with_scripts(cut) or cut):
            words = bare(part.words)
            self._meet([*words, part.source])
            if not words or k in writes:
                continue
            if plainly_a_check(words):
                for own in steps:
                    own.tested = True
            elif part_shows(part):
                # `./send.sh | tail` shows what the script printed, and not what came of it.
                if code == 0 and (part.joint != "|" or places_shown(part)):
                    self._look(steps)
            elif k in line.checks or (words[0] == "git" and not part_looks(part)):
                self._did(steps, _kind(part, words), worked=code == 0 and k in line.checks)
        self._meet(write.file for write in line.writes)

    def _did(self, steps: Sequence[OwnWork], kind: str, *, worked: bool) -> None:
        """Something that the app cannot read. The first is what the step did; another that
        works after it is a look at what came of it, ``./mail --sent`` after ``./send.sh``:
        for the app it always was a check that passed."""
        for own in steps:
            again = kind == own.last
            seen = worked and own.acted and (not again or own.looked is not None)
            own.acted, own.last = True, kind
            own.looked = len(self._met) if seen else None

    def _look(self, steps: Sequence[OwnWork]) -> None:
        for own in steps:
            if own.acted:
                own.looked = len(self._met)

    def _meet(self, names: Iterable[str]) -> None:
        for name in filter(_is_document, names):
            place = os.path.join(self._root or "", os.path.expanduser(name))
            for file in glob.glob(place) if glob.has_magic(place) else [place]:
                self._met.setdefault(os.path.realpath(file), len(self._met))


def only_checks(command: str, root: Path | None) -> bool:
    """Whether the app may tell the agent to run *command*: it is plainly a test, a build or
    a lint, or it only looks. What any other does nobody knows, and many a step has the very
    command that does it for its check: ``./send.sh``."""
    if looks_only(command):
        return True
    if not plainly_checks("shell", {"command": command}, root):
        return False
    line = read_line(command, root)
    names = [name[2:] if name[0] == "cd" else name for name in line.names] if line else []
    # A program or a script, and no sentence: "Verify that ./send.sh prints ...".
    return all(known_check(words) or "." in words[0] for words in names)


def _is_document(file: str) -> bool:
    return os.path.splitext(file)[1].lower() in DOC_SUFFIXES


def _saves_list(name: str, result: ToolResult) -> bool:
    return name == "task_list" and took_effect(result)


def _in_progress(items: Sequence[TaskListItem]) -> list[str]:
    return [item.content for item in items if item.status == "in_progress"]


def _done_with(before: Sequence[TaskListItem], after: Sequence[TaskListItem]) -> set[str]:
    """The steps in progress that the reply finished while it took up another: it began one,
    or ticked off one that never had its turn."""
    was, had = set(_in_progress(before)), {i.content for i in before if i.status == "done"}
    now = {item.content for item in after if item.status in ("in_progress", "done")}
    return {i.content for i in after if i.status == "done"} & was if now - was - had else set()


def _kind(part: Part, words: Sequence[str]) -> str:
    """What tells one action from another: the program with its options, and the first word
    after it when the program is no script of the project's own. ``./pay.sh bob`` after
    ``./pay.sh ann`` pays again, and looks at nothing."""
    said = [*words, *part.fed]
    if not given_code(words):
        options = [word for word in words[1:] if word.startswith("-")]
        first = [word for word in words[1:] if not word.startswith("-")][:1]
        script = os.sep in part.words[0]
        said = [words[0], *([] if script else first), *options]
    # Not as it was written: a command may hold a secret, and this goes in the chat's row.
    return hashlib.sha256("\0".join(said).encode("utf-8", "replace")).hexdigest()[:16]
