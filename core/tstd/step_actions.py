"""What each step of the list did itself, so that another step's report does not make it old
(TD-5609).

A step sent the letters with ``./send.sh`` and looked at the mail log. Then the next step
wrote ``report.md``, and the letters counted as unchecked: the agent was asked for a check,
ran ``./send.sh`` once more, and every letter went out twice. So what runs while a step is in
progress is kept here, as far as the calls say what it was. A step stands when it

- did something that the app cannot read (a script, ``git push``, a connected service), and
  edited no file of the work;
- was looked at after the last such thing: a file or a folder was read, or a command ran that
  says it only asks (``./mail --sent``). A second script shows nothing of the first;
- ran no test, build, lint or type check and used no browser or desktop tool. Those check the
  files as they are, so every edit makes them old;

and when nothing of the work changed after it but a document that nobody can have worked
from: a new one in the project's own folder, where no other of its kind lies. Code, a page,
settings, data or a text that was there may be what ``./send.sh`` reads, whoever read or
named it: after an edit of one, or a script of another step, the app asks for a look.

This checks no edit: each still wants its own check before the step that made it is done,
and before the job is.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping, Sequence
from dataclasses import astuple, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .autonomy.dod import shell_exit_code
from .command_runners import bare
from .look_only import part_looks, part_shows, places_shown
from .run_again import only_asks, only_checks, own_program, service_asks
from .shell_edits import line_writes
from .shell_parts import parts
from .shell_scripts import with_scripts
from .work_checks import changed_files, changes_the_work, own_code, took_effect

if TYPE_CHECKING:
    from .file_changes import FileChanges
    from .protocol import TaskListItem
    from .tools.results import ToolResult

_Call = tuple[str, Mapping[str, Any], "ToolResult"]

#: Stands between a connected service (MCP) and the name of its tool.
_OF_A_SERVICE = "__"
_ON_SCREEN = ("browser_", "desktop_")
_READS = frozenset({"fs_read", "fs_list", "fs_grep", "web_fetch"})
#: They are no checks (:mod:`tstd.check_commands`), and where they do not only look they
#: send something, or run what does.
_RUN_MORE = frozenset({".", "awk", "find", "gawk", "git", "source", "xargs"})
#: What people read, and no script by itself. A ``.txt`` is a list of guests as often.
_REPORTS = frozenset({".adoc", ".markdown", ".md", ".org", ".rst", ".tex"})
#: Every project has these, and tools read them: they are no report, and say nothing of what
#: a new document beside them is.
_OF_EVERY_PROJECT = frozenset(
    {"AGENTS", "CHANGELOG", "CHANGES", "CLAUDE", "CONTRIBUTING", "HISTORY", "LICENSE"}
    | {"NOTICE", "README", "SECURITY", "TODO"}
)


@dataclass
class OwnWork:
    """What the calls of one step were."""

    #: It did something that the app cannot read.
    acted: bool = False
    #: It edited the work, or ran a line that nobody can read.
    edited: bool = False
    #: It ran a test, a build or the like, or used the screen.
    tested: bool = False
    #: It was looked at after it last acted.
    looked: bool = False
    #: Something that it may have worked from changed since it last acted. A look does not
    #: make up for that: the new code is not online because somebody looked at the old.
    old: bool = False
    #: The documents that other steps made since then.
    since: list[str] = field(default_factory=list)


class StepActions:
    """The own work of each step, by its text on the list."""

    def __init__(self) -> None:
        self._steps: dict[str, OwnWork] = {}
        self._root: Path | None = None

    def place(self) -> dict[str, Any]:
        """What is known, for the chat's row: no command, for one may hold a secret."""
        return {"steps": {name: list(astuple(own)) for name, own in self._steps.items()}}

    def stand_at(self, place: Mapping[str, Any]) -> None:
        """Go on from *place* after a restart."""
        self._steps = {name: OwnWork(*own) for name, own in place.get("steps", {}).items()}

    def renamed(self, old: str, new: str) -> None:
        if old in self._steps:
            self._steps[new] = self._steps.pop(old)

    def acted(self, step: str) -> bool:
        """Whether *step* already did something that the app cannot read."""
        own = self._steps.get(step)
        return own is not None and own.acted

    def edited(self, step: str) -> bool:
        """Whether *step* edited the work, as far as its calls say."""
        own = self._steps.get(step)
        return own is not None and own.edited

    def stands(self, step: str) -> bool:
        """Whether *step* is as it was when it was looked at, whatever was edited since."""
        own = self._steps.get(step)
        return own is not None and own.looked and not (own.edited or own.tested or own.old)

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
        *files* read what the calls were to change, before and after."""
        self._root = root
        lists = [k for k, (name, _, ran_so) in enumerate(ran) if _saves_list(name, ran_so)]
        split = lists[-1] if lists else len(ran)
        was, now = _in_progress(before), _in_progress(after)
        done_with = _done_with(before, after)
        for k, (name, arguments, result) in enumerate(ran):
            if not took_effect(result):
                continue
            mine = {s: self._steps.setdefault(s, OwnWork()) for s in (was if k < split else now)}
            edits = self._edits(name, arguments, files)
            for step, own in self._steps.items() if edits is None or edits else ():
                # Looked at, and done with this reply: the file is the next step's.
                others = k < split and step in done_with and own.looked
                if step in mine and not others:
                    own.edited = True
                elif own.acted and not self._only_reports(own, edits, files):
                    own.old = True
            self._take(name, arguments, result, list(mine.values()))

    def _edits(
        self, name: str, arguments: Mapping[str, Any], files: FileChanges
    ) -> frozenset[str] | None:
        """The files of the work that a call changed; None when nobody knows which."""
        if name != "shell":
            if not changes_the_work(name, arguments, self._root):
                return frozenset(files.unsaid(arguments))
            return changed_files(name, arguments, self._root) or None
        # What its words say, and what changed without a word.
        command = str(arguments.get("command") or "")
        said, found = files.says(command, self._root), files.by_command(command, self._root)
        if parts(command) is None or said.unnamed or found.unnamed:
            return None
        named = (*said.before, *said.after, *found.before, *found.after)
        return frozenset(os.path.normpath(os.path.join(self._root or "", f)) for f in named)

    def _only_reports(
        self, own: OwnWork, edits: Collection[str] | None, files: FileChanges
    ) -> bool:
        """Whether *edits* are all documents that the step of *own* cannot have worked from."""
        if edits is None or self._root is None:
            return False
        for file in edits:
            if file in own.since:
                continue
            if not files.made(file, self._root) or not self._is_report(Path(file), own.since):
                return False
            own.since.append(file)
        return True

    def _is_report(self, file: Path, since: Collection[str]) -> bool:
        """Whether *file* lies in the project's own folder, alone of its kind: of the pages of
        a site, the chapters of a book or the letters that go out there are more."""
        kind, top = file.suffix.lower(), Path(os.path.normpath(self._root or ""))
        if kind not in _REPORTS or _of_every_project(file) or file.parent != top:
            return False
        try:
            beside = [each for each in top.iterdir() if each.suffix.lower() == kind]
        except OSError:
            return False
        known = {str(file), *since}
        return all(_of_every_project(each) or str(each) in known for each in beside)

    def _take(
        self,
        name: str,
        arguments: Mapping[str, Any],
        result: ToolResult,
        mine: Sequence[OwnWork],
    ) -> None:
        """What a call did for the steps *mine*, its edits aside."""
        shown = result.status == "success"  # and no restart cut it off
        if name == "shell":
            self._ran(str(arguments.get("command") or ""), result, mine)
        elif name.startswith(_ON_SCREEN):
            for own in mine:
                own.tested = True
        elif name in _READS or (
            _OF_A_SERVICE in name and service_asks(name.rpartition(_OF_A_SERVICE)[2])
        ):
            if shown:
                _look(mine)
        elif _OF_A_SERVICE in name:
            _act(mine)

    def _ran(self, command: str, result: ToolResult, mine: Sequence[OwnWork]) -> None:
        cut = parts(command) or []
        line = line_writes(command, self._root)
        writes = {write.at for write in line.writes}
        _, code = own_code(command, shell_exit_code(result.output), result.output)
        for k, part in enumerate(with_scripts(cut) or cut):
            words = bare(part.words)
            if not words or k in writes:
                continue
            if only_checks(words):
                for own in mine:
                    own.tested = True
            elif part.in_text:  # `cat <<EOF` with a `$(./send.sh)` in the text sends
                self._acts(mine)
            elif not own_program(part) and part_looks(part):
                # `./send.sh | tail` shows what the script printed, and not what came of it.
                if code == 0 and part_shows(part) and (part.joint != "|" or places_shown(part)):
                    _look(mine)
            elif only_asks(part):
                if code == 0:
                    _look(mine)
            elif k in line.checks or words[0] in _RUN_MORE:
                self._acts(mine, files=words[0] != "git")

    def _acts(self, mine: Sequence[OwnWork], *, files: bool = True) -> None:
        """A command of the steps *mine* did something that nobody can read. Which files it
        wrote nobody knows either, unless *files* says that it wrote none."""
        _act(mine)
        for own in self._steps.values() if files else ():
            if not any(own is each for each in mine):
                own.old = own.acted


def _act(steps: Sequence[OwnWork]) -> None:
    for own in steps:
        own.acted, own.looked, own.old, own.since = True, False, False, []


def _look(steps: Sequence[OwnWork]) -> None:
    for own in steps:
        own.looked = own.acted


def _of_every_project(file: Path) -> bool:
    return file.stem.upper() in _OF_EVERY_PROJECT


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
