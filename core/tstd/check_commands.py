"""What the exit code of a shell command line says about the work (TD-5520, TD-5521).

A review ends with "found nothing to fix", and a job with "Done and checked",
only when a check passed. Any command that ended with 0 used to count as one:
``mkdir -p dist`` after tests that failed, and ``pytest | tail -5``, whose exit
code is ``tail``'s. So a line is read for what checks it holds, and for which of
them its exit code speaks (:mod:`tstd.line_ends`).

What is not a check: looking and printing, moving files about, git, and
installing packages. They get the work ready, or show what was written; none
says whether it works. Neither does asking a tool for its version, its help or
its tests (:mod:`tstd.tool_lookups`). Every other command is one, as before.
Inside ``$( … )`` and backticks only what is plainly a check counts:
``dir=$(mktemp -d)`` fetches a value.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from .command_runners import bare
from .line_ends import line_end
from .look_only import part_looks
from .plain_checks import by_file_name, plainly_a_check
from .shell_parts import Part, parts
from .shell_scripts import script_of, with_scripts
from .tool_lookups import asks_about_itself
from .tools.shell_write_forms import perl_files

#: One check, however its line was wrapped: its program and its arguments, after
#: ``cd <folder>`` when it runs in another folder than the workspace.
CheckName = tuple[str, ...]

#: Programs whose success says nothing about the work.
_NOT_CHECKS = frozenset(
    {".", "awk", "cat", "chmod", "chown", "cp", "dd", "disown", "exit", "export", "file"}
    | {"find", "for", "gawk", "git", "grep", "gunzip", "gzip", "jobs", "kill", "killall", "less"}
    | {"ln", "ls", "man", "mkdir", "more", "mv", "patch", "pkill", "popd", "pushd", "pwd", "read"}
    | {"return", "rg", "rm", "rmdir", "sed", "set", "source", "stat", "tail", "tar", "tee", "touch"}
    | {"trap", "uniq", "unset", "unzip", "venv", "wait", "xargs", "zip"}
)
#: Looks, but at the work: `test -f dist/app.js` says whether the build made it.
_CHECKS_BY_LOOKING = frozenset({"[", "cksum", "cmp", "comm", "diff", "jq", "test"})
#: What fetches and unpacks what the work needs, and the first argument it does it with.
_INSTALLERS = frozenset(
    {"apk", "apt", "apt-get", "brew", "bun", "bundle", "cargo", "composer", "conda"}
    | {"corepack", "dnf", "gem", "npm", "pacman", "pip", "pip3", "pipenv", "pipx"}
    | {"playwright", "pnpm", "poetry", "uv", "yarn", "yum"}
)
_INSTALLS = frozenset(
    {"add", "ci", "i", "install", "lock", "pip", "remove", "sync", "uninstall", "update"}
    | {"upgrade", "venv"}
)
_SCRIPT_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun"})
#: Flags that change what a check prints, not what it checks.
_PRINT_FLAGS = re.compile(
    r"^(-q+|-v+|-x|-s|-r[a-zA-Z]+|--quiet|--silent|--verbose|--exitfirst|--no-header"
    r"|--tb=.*|--colou?r(=.*)?|--no-colou?r)$"
)
#: A line the scanner cannot cut, whose output still goes into a filter.
_FILTERED = re.compile(r"\|&?\s*(tail|head|tee|grep|rg|cat|sed|awk|sort|less|wc)\b[^|;&]*$")

#: The signals that stop a program from outside. Another one is a crash.
_STOP_SIGNALS = frozenset({1, 2, 9, 15})
_TIMED_OUT, _NOT_FOUND = 124, 127

STILL_RAN = "was still running when it was last read"
WAS_STOPPED = "was stopped before it ended"
RAN_OUT_OF_TIME = "ran out of time (exit code 124)"
NOT_FOUND = "did not run: the program was not found (exit code 127)"


@dataclass(frozen=True)
class Reading:
    """What a run's exit code said of the checks on its line."""

    passed: frozenset[CheckName] = frozenset()
    #: The code is the one of one of these.
    failed: frozenset[CheckName] = frozenset()
    #: These may have failed, and the code does not say.
    hidden: frozenset[CheckName] = frozenset()
    #: These never ran to an end of their own, and why.
    unended: frozenset[CheckName] = frozenset()
    why: str = ""


@dataclass(frozen=True)
class CheckLine:
    """The checks a command line runs."""

    #: The checks by their place in *found*.
    checks: dict[int, CheckName]
    found: tuple[Part, ...] = ()
    #: Those that plainly test, build, lint or type-check.
    plain: frozenset[CheckName] = frozenset()
    #: Those of *plain* that only the file name of a script calls a check.
    by_name: frozenset[CheckName] = frozenset()
    #: The whole line runs under ``timeout``.
    timed: bool = False

    @property
    def names(self) -> frozenset[CheckName]:
        return frozenset(self.checks.values())

    def read(self, code: int | None) -> Reading:
        """What *code* says; None is a run that has not ended."""
        if code is None:
            return Reading(unended=self.names & self.plain, why=STILL_RAN)
        if -code in _STOP_SIGNALS:
            return Reading(unended=self.names & self.plain, why=WAS_STOPPED)
        if not self.found:  # a line the scanner cannot cut: it is one check
            if any(_FILTERED.search(line) for (line,) in self.names):
                return Reading(hidden=self.names)
            return Reading(failed=self.names) if code else Reading(passed=self.names)
        end = line_end(self.found, self.checks, code)
        unended, why = self._unended(end.failed, code)
        if why:
            sure = end.failed - unended
            end = line_end(self.found, self.checks, code, sure=sure)
        passed, failed = self._names(end.passed), self._names(end.failed - unended)
        return Reading(
            passed=passed,
            failed=failed,
            hidden=self._names(end.hidden) - passed - failed,
            unended=self._names(unended) & (self.plain if why == WAS_STOPPED else self.names),
            why=why,
        )

    def _unended(self, failed: frozenset[int], code: int) -> tuple[frozenset[int], str]:
        """Those of *failed* whose code says that they never ran to an end, and why."""
        if code == _TIMED_OUT:
            timed = {k for k, part in enumerate(self.found) if self.timed or part.timed}
            return (failed & timed, RAN_OUT_OF_TIME) if timed else (frozenset(), "")
        if code == _NOT_FOUND:
            return failed, NOT_FOUND
        if code - 128 in _STOP_SIGNALS:
            return failed, WAS_STOPPED
        return frozenset(), ""

    def _names(self, places: Collection[int]) -> frozenset[CheckName]:
        return frozenset(self.checks[k] for k in places)


def read_line(command: str, root: Path | None = None) -> CheckLine | None:
    """The checks of *command*, or None when it holds none. *root* is where it starts."""
    line = " ".join(command.split())
    if not line:
        return None
    found = parts(command)
    if found is None:
        return CheckLine({0: (line,)})
    script = script_of(found)
    if script is not None:
        inner = read_line(script, root)
        return replace(inner, timed=True) if inner and found[-1].timed else inner
    found = with_scripts(found)
    folders = folders_of(found, root)
    checks: dict[int, CheckName] = {}
    plain: set[CheckName] = set()
    by_name: set[CheckName] = set()
    for k, part in enumerate(found):
        words = bare(part.words)
        plainly = plainly_a_check(words)
        # A server in the background is there for the check after it.
        if _is_check(part) and (plainly or not (part.background or part.depth)):
            checks[k] = _name(part, folders[k])
            plain |= {checks[k]} if plainly else set()
            by_name |= {checks[k]} if by_file_name(words, "/" in part.words[0]) else set()
    if not checks:
        return None
    return CheckLine(checks, tuple(found), frozenset(plain), frozenset(by_name))


def folders_of(found: Sequence[Part], root: Path | None) -> list[str]:
    """The folder each command runs in, as the ``cd`` before it says; "" is *root*."""
    here, earlier = "", ""
    outer: list[str] = []  # where the shell was at every group that is still open
    folders: list[str] = []
    for part in found:
        outer.extend(here for _ in part.opens)
        folders.append(here)
        words = part.words
        if words[:1] in (("cd",), ("pushd",)):
            to = next((w for w in reversed(words[1:]) if w == "-" or not w.startswith("-")), "~")
            here, earlier = earlier if to == "-" else _inside(here, to, root), here
        elif words[:1] == ("popd",):
            here, earlier = earlier, here
        for bracket in part.closes:
            before = outer.pop() if outer else here
            here = before if bracket == ")" else here
    return folders


def _inside(here: str, to: str, root: Path | None) -> str:
    """*to* from *here*, relative to *root* when it is in there."""
    path = os.path.normpath(os.path.join(here, to))
    if root is not None and os.path.isabs(path):
        for top in (os.path.normpath(root), os.path.realpath(root)):
            if path == top or path.startswith(top + os.sep):
                path = os.path.relpath(path, top)
    return "" if path == os.curdir else path


def _is_check(part: Part) -> bool:
    words = bare(part.words)
    if not words or words[0] in _NOT_CHECKS or _installs(words):
        return False
    if asks_about_itself(words, part.words[0]):
        return False
    if words[0] == "perl" and perl_files(words[1:]) is not None:
        return False  # `perl -pi` edits files, as `sed -i` does
    return words[0] in _CHECKS_BY_LOOKING or not part_looks(replace(part, words=tuple(words)))


def _installs(words: Sequence[str]) -> bool:
    first = next((w for w in words[1:] if not w.startswith("-")), "")
    if words[0] not in _INSTALLERS or words[1:2] == ["run"]:
        return False
    return first in _INSTALLS or (words[0] == "yarn" and not first)


def _name(part: Part, folder: str) -> CheckName:
    words = bare(part.words)
    if len(words) > 2 and words[0] in _SCRIPT_RUNNERS and words[1] == "run":
        del words[1]  # `npm run test` is `npm test`
    name = (words[0], *(w for w in words[1:] if not _PRINT_FLAGS.match(w)), *part.fed)
    return ("cd", folder, *name) if folder else name
