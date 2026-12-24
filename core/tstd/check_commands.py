"""What the exit code of a shell command line says about the work (TD-5520, TD-5521).

A review ends with "found nothing to fix", and a job with "Done and checked",
only when a check passed. Any command that ended with 0 used to count as one:
``mkdir -p dist`` after tests that failed, and ``pytest | tail -5``, whose exit
code is ``tail``'s. So a line is read for two things: whether it holds a check
at all, and whether its exit code is that check's own.

What is not a check: looking and printing, moving files about, git, and
installing packages. They get the work ready, or show what was written; none
says whether it works. Every other command is one, as before.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from .look_only import part_looks
from .policy_shell_words import SHELLS, program_name, run_strings
from .shell_parts import Part, parts

#: One check, however its line was wrapped: its program and its arguments.
CheckName = tuple[str, ...]

#: Programs whose success says nothing about the work.
_NOT_CHECKS = frozenset(
    {".", "awk", "cat", "chmod", "chown", "cp", "disown", "exit", "export", "file"}
    | {"find", "for", "git", "grep", "gunzip", "gzip", "jobs", "kill", "killall", "less"}
    | {"ln", "ls", "mkdir", "more", "mv", "pkill", "popd", "pushd", "pwd", "read", "return"}
    | {"rg", "rm", "rmdir", "sed", "set", "source", "stat", "tail", "tar", "tee", "touch"}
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
#: What only starts the command after it.
_RUNNERS = (("uv", "run"), ("poetry", "run"), ("pipenv", "run"), ("python", "-m"), ("npx",))
_SCRIPT_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun"})
#: Flags that change what a check prints, not what it checks.
_PRINT_FLAGS = re.compile(
    r"^(-q+|-v+|-x|-s|-r[a-zA-Z]+|--quiet|--silent|--verbose|--exitfirst|--no-header"
    r"|--tb=.*|--colou?r(=.*)?|--no-colou?r)$"
)
_PYTHON = re.compile(r"^python[0-9.]*$")
_INTERPRETERS = frozenset({"python", "node", "deno", "bun", "ruby", "perl", "php"})
_CODE_FLAGS = frozenset({"-c", "-e", "-p", "-r", "-", "--eval", "--print", "eval"})
#: A line the scanner cannot cut, whose output still goes into a filter.
_FILTERED = re.compile(r"\|&?\s*(tail|head|tee|grep|rg|cat|sed|awk|sort|less|wc)\b[^|;&]*$")


@dataclass(frozen=True)
class CheckLine:
    """The checks a command line runs, and what its exit code says of them."""

    names: frozenset[CheckName]
    #: The line ends with 0 only when all of them passed.
    zero_tells: bool = True
    #: Another exit code is that of one of them.
    failure_tells: bool = True
    #: The interpreter of a line with one check, when it has one.
    interpreter: str | None = None
    #: That check is code written into the line itself.
    one_off: bool = False

    def passed(self, code: int | None) -> bool | None:
        """Whether the checks passed, or None when *code* does not say."""
        if code is None:
            return None
        if code == 0:
            return True if self.zero_tells else None
        return False if self.failure_tells else None


def read_line(command: str) -> CheckLine | None:
    """The checks of *command*, or None when it holds none."""
    line = " ".join(command.split())
    if not line:
        return None
    found = parts(command)
    if found is None:
        told = _FILTERED.search(line) is None
        return CheckLine(frozenset({(line,)}), told, told)
    if len(found) == 1 and found[0].words and program_name(found[0].words[0]) in SHELLS:
        scripts = run_strings(list(found[0].words), True)
        if scripts:
            return read_line(scripts[0][0])
    checks = {k for k, part in enumerate(found) if _is_check(part) and not part.condition}
    if not checks:
        # `if pytest; then echo ok; fi` ends with echo's code: it says nothing.
        asked = frozenset(_name(part) for part in found if _is_check(part))
        return CheckLine(asked, zero_tells=False, failure_tells=False) if asked else None
    zero, failure = _tells(found, checks)
    names = frozenset(_name(found[k]) for k in checks)
    if len(checks) > 1:
        return CheckLine(names, zero, failure)
    only = found[min(checks)]
    program = _bare(only.words)[0]
    interpreter = program if program in _INTERPRETERS else None
    return CheckLine(names, zero, failure, interpreter, _is_one_off(only))


def changes_files(command: str) -> bool:
    """Whether *command* changes the work without being a check of it: a file written
    with ``cat > …``, an edit in place, or a package installed."""
    found = parts(command) or []
    if any(_changes_files(part) for part in found):
        return True
    # `pytest | tee log` keeps a check's output.
    return any(_bare(p.words)[:1] == ["tee"] for p in found) and not any(map(_is_check, found))


def _changes_files(part: Part) -> bool:
    words = _bare(part.words)
    if _is_check(part) or not words:
        return False
    if part.writes or _installs(words):
        return True
    return words[0] == "sed" and any(w.startswith("-i") for w in words)


def _is_check(part: Part) -> bool:
    words = _bare(part.words)
    if not words or part.background or words[0] in _NOT_CHECKS or _installs(words):
        return False
    return words[0] in _CHECKS_BY_LOOKING or not part_looks(part)


def _installs(words: Sequence[str]) -> bool:
    first = next((w for w in words[1:] if not w.startswith("-")), "")
    if words[0] not in _INSTALLERS or words[1:2] == ["run"]:
        return False
    return first in _INSTALLS or (words[0] == "yarn" and not first)


def _bare(words: Sequence[str]) -> list[str]:
    """*words* from the program that does the work, without its folder."""
    left = list(words)
    if left:
        left[0] = program_name(left[0])
        left[0] = "python" if _PYTHON.match(left[0]) else left[0]
    for runner in _RUNNERS:
        if tuple(left[: len(runner)]) == runner and len(left) > len(runner):
            return _bare(left[len(runner) :])
    return left


def _name(part: Part) -> CheckName:
    words = _bare(part.words)
    if len(words) > 2 and words[0] in _SCRIPT_RUNNERS and words[1] == "run":
        del words[1]  # `npm run test` is `npm test`
    return (words[0], *(w for w in words[1:] if not _PRINT_FLAGS.match(w)), *part.fed)


def _is_one_off(part: Part) -> bool:
    words = _bare(part.words)
    written = bool(part.fed or _CODE_FLAGS.intersection(words[1:3]))
    return written and words[0] in _INTERPRETERS


def _tells(found: list[Part], checks: set[int]) -> tuple[bool, bool]:
    """Whether 0 says that all of *checks* passed, and whether another code is one's own."""
    strict, whole_pipe = _shell_options(found)
    proven, ending = _status_from(found, strict=strict, whole_pipe=whole_pipe)
    looped = not strict and any(part.words[:1] == ("for",) for part in found)
    guarded = any(_gives_up(part) for part in found)
    return checks <= proven and (guarded or not looped), bool(checks & ending)


def _shell_options(found: list[Part]) -> tuple[bool, bool]:
    """Whether the line stops at the first failure, and counts a whole pipe."""
    sets = [part.words[1:] for part in found if part.words[:1] == ("set",)]
    strict = any(re.match(r"-[a-z]*e", word) for words in sets for word in words)
    return strict, any("pipefail" in words for words in sets)


def _gives_up(part: Part) -> bool:
    """``|| exit 1``: the line does not go on past the command before it."""
    return part.joint == "||" and part.words[:1] in (("exit",), ("return",), ("false",))


def _status_from(found: list[Part], *, strict: bool, whole_pipe: bool) -> tuple[set[int], set[int]]:
    """The commands that must have passed for the line to end with 0, and those whose
    failure can be its exit code: read from its end, where its exit code comes from."""
    proven: set[int] = set()
    ending: set[int] = set()
    sure = True  # nothing after this command can turn its failure into a 0
    k = len(found) - 1
    while k >= 0:
        if _gives_up(found[k]):
            joint = "&&"
        else:
            ending.add(k)
            joint = found[k].joint
            if sure and joint != "||":
                proven.add(k)
            sure = sure and joint != "||"
        while joint == "|" and not whole_pipe:
            k -= 1
            joint = found[k].joint
        stops = joint in (";", "&") and not strict and not _guards(found, k)
        if stops:
            break
        k -= 1
    return proven, ending


def _guards(found: list[Part], k: int) -> bool:
    """Whether the command before *k* ends the line when what it follows failed."""
    return k > 0 and _gives_up(found[k - 1])
