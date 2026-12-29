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

A line can print the code it hides: ``npm test; echo "exit=$?"``. When its last
line of output is that text with a number in it, the number is the exit code
(:func:`printed_code`). Behind a pipe that takes ``${PIPESTATUS[0]}``, which only
bash knows. One printed further up is a code too, of what stands before it
(:func:`printed_codes`, TD-5590). What else a command prints is never read.
"""

from __future__ import annotations

import os
import re
import shlex
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from .command_runners import bare
from .line_ends import line_end, signs_of
from .look_only import part_looks
from .plain_checks import INTERPRETERS, given_code, plainly_a_check
from .shell_parts import Part, parts
from .shell_scripts import cut_line, with_scripts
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
#: They answer a question; `[[ … ]]` and `(( … ))` are read as `[ … ]`.
_QUESTIONS = frozenset({"[", "test"})
#: Looks, but at the work: `test -f dist/app.js` says whether the build made it.
_CHECKS_BY_LOOKING = _QUESTIONS | {"cksum", "cmp", "comm", "diff", "jq"}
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
_FOR_A_FILE = (("-d",), ("-e",), ("-f",), ("-r",), ("-s",), ("-x",))
#: What only the shell can spell out.
UNREAD_NAME = re.compile(r"[$`*?[~]")
#: Where the commands of a line that cannot be cut may begin.
_PIECES = re.compile(r"[;&|\n(){}]+|\b(?:do|then|else)\b")
_LEAVES_WITH_0 = re.compile(r"\bexit\s+0\b")
_SHELL_SCRIPT = re.compile(r"\s-\w*c\s+['\"]")

#: The signals that stop a program from outside. Another one is a crash.
_STOP_SIGNALS = frozenset({1, 2, 9, 15})
_TIMED_OUT, _NOT_FOUND = 124, 127

STILL_RAN = "was still running when it was last read"
WAS_STOPPED = "was stopped before it ended"
RAN_OUT_OF_TIME = "ran out of time (exit code 124)"
NOT_FOUND = "did not run: the program was not found (exit code 127)"
DID_NOT_RUN = "did not run"
#: What failed when a line leaves with a code of its own, and all of its checks passed.
LINE_ITSELF: CheckName = ("exit",)


@dataclass(frozen=True)
class Reading:
    """What a run's exit code said of the checks on its line."""

    passed: frozenset[CheckName] = frozenset()
    #: The code is the one of one of these.
    failed: frozenset[CheckName] = frozenset()
    #: These may have failed, and the code does not say.
    hidden: frozenset[CheckName] = frozenset()
    #: Those of them that did fail: ``! npm test`` that ended with 0.
    surely: frozenset[CheckName] = frozenset()
    #: These never ran to an end of their own, and why.
    unended: frozenset[CheckName] = frozenset()
    why: str = ""
    #: What failed is a guess: the code came from a question on the line.
    guessed: bool = False
    #: The codes of those of *failed* that are known one by one, the first one first, and
    #: those of them in whose place another check of the line passed.
    codes: Mapping[CheckName, int] = field(default_factory=dict)
    passed_instead: frozenset[CheckName] = frozenset()

    def failed_with(self, code: int) -> int:
        """The code to name for what failed on a line that ended with *code*."""
        return next(iter(self.codes.values()), code)


@dataclass(frozen=True)
class Told:
    """How single checks of a line ended, whatever the line's own code hides (TD-5590)."""

    passed: frozenset[CheckName] = frozenset()
    #: Each with its own code, in the order they ended.
    failed: Mapping[CheckName, int] = field(default_factory=dict)
    #: These never ran to an end of their own, and why.
    unended: Mapping[CheckName, str] = field(default_factory=dict)
    #: Those of *failed* in whose place another check passed: ``npm test || pytest``.
    passed_instead: frozenset[CheckName] = frozenset()
    #: These never began: the line's code says nothing of them, and they are open only if
    #: nobody knows why the line went past them.
    never: frozenset[CheckName] = frozenset()

    @property
    def names(self) -> frozenset[CheckName]:
        return self.passed.union(self.failed, self.unended, self.never)

    def over(self, said: Reading) -> Reading:
        """*said* by the line's code, with what is known of each check in its place."""
        never = said.hidden & self.never
        others = said.unended - self.names
        unended = others.union(self.unended, never)
        whys = [*([said.why] if others else ()), *self.unended.values(), DID_NOT_RUN]
        return Reading(
            passed=(said.passed - self.names) | self.passed,
            # (A `|` with the keys of a dict makes a set that others can change.)
            failed=(said.failed - self.names).union(self.failed),
            hidden=said.hidden - self.names,
            surely=said.surely - self.names,
            unended=unended,
            why=whys[0] if unended else said.why,
            guessed=said.guessed and not self.failed,
            codes=self.failed,
            passed_instead=self.passed_instead,
        )


@dataclass(frozen=True)
class CheckLine:
    """The checks a command line runs."""

    #: The checks by their place in *found*.
    checks: dict[int, CheckName]
    found: tuple[Part, ...] = ()
    #: Those that plainly test, build, lint or type-check.
    plain: frozenset[CheckName] = frozenset()
    #: Whether a command ended with 0, by its place, where the folder says it, or a code
    #: that the line printed.
    known: Mapping[int, bool] = field(default_factory=dict)
    #: The checks whose own code is known (:mod:`tstd.line_codes`).
    told: Told | None = None

    @property
    def names(self) -> frozenset[CheckName]:
        return frozenset(self.checks.values())

    def same(self, name: CheckName) -> CheckName | None:
        """The check of this line that *name* is: itself, or the only one of its words in a
        folder that the line does not say, as in ``cd "$dir" && npm test``."""
        if name in self.names:
            return name
        words = _in_its_folder(name)[1]
        found = [
            check
            for check in self.names
            if (its := _in_its_folder(check))[1] == words
            and (not self.found or UNREAD_NAME.search(its[0]))
        ]
        return found[0] if len(found) == 1 else None

    def read(self, code: int | None) -> Reading:
        """What *code* says; None is a run that has not ended."""
        said = self._read(code)
        if self._unclear():
            # (What bash makes of the `return` has a code too, so a failure is nobody's.)
            failed = frozenset[CheckName]() if self._returns() else said.failed
            hidden = self.names - failed - said.unended
            guessed = said.guessed and bool(failed)
            said = replace(said, passed=frozenset(), failed=failed, hidden=hidden, guessed=guessed)
        if self.told is None:
            return said
        said = self.told.over(said)
        its_own = self._leaves_by_itself() or self._waits()
        if code and its_own and not (said.failed or said.unended or said.hidden):
            # `npm test || exit 1; [ -f dist/app.js ] || exit 1`: the tests passed, and the
            # line itself says that something is wrong.
            return replace(said, failed=frozenset({LINE_ITSELF}), guessed=True)
        return said

    def _read(self, code: int | None) -> Reading:
        if code is None:
            return Reading(unended=self.names & self.plain, why=STILL_RAN)
        if -code in _STOP_SIGNALS:
            return Reading(unended=self.names & self.plain, why=WAS_STOPPED)
        if not self.found:  # a line that cannot be cut: nobody knows whose code it is
            return Reading(failed=self.names) if code else Reading(hidden=self.names)
        end = line_end(self.found, self.checks, code, known=self.known)
        unended, why = self._unended(end.failed, code)
        if why:
            sure = end.failed - unended
            end = line_end(self.found, self.checks, code, sure=sure, known=self.known)
        passed, failed = self._names(end.passed), self._names(end.failed - unended)
        hidden, guessed = self._names(end.hidden), False
        asked, own = self._questions(end.passed), self._leaves_by_itself()
        if code and asked and not end.failed:
            # `if [ $rc -ne 0 ]; then exit 1; fi`: that the question came true is no pass.
            # The code speaks for what may have failed before it, or else for the question.
            # Without a code of the line's own it is that of the last command:
            # `if [ -f x ]; then grep y x; fi`.
            passed = self._names(end.passed - asked)
            if not own:
                hidden |= self._names(asked)
            elif guessed := not hidden & self.plain:
                failed = hidden or self._names(asked)
        elif failed and not own and end.failed == self._questions(end.unsure):
            # `[ -f x ] && grep y x`: the file is not there, or `grep` found nothing in it.
            failed, hidden = frozenset(), hidden | failed
        return Reading(
            passed=passed,
            failed=failed,
            hidden=hidden - passed - failed,
            surely=(self._names(end.surely) & self.plain) - passed - failed,
            unended=self._names(unended) & (self.plain if why == WAS_STOPPED else self.names),
            why=why,
            guessed=guessed,
        )

    def _questions(self, places: Collection[int]) -> frozenset[int]:
        """Those of *places* that only ask: ``[ -f x ]``."""
        return frozenset(k for k in places if (bare(self.found[k].words) or [""])[0] in _QUESTIONS)

    def _unclear(self) -> bool:
        """Whether nobody can tell from the line what its code speaks for (TD-5608): it has an
        ``eval``, a ``return`` that no function has, a function whose end can't be told, or a
        ``trap`` that leaves with 0. Then that code says of none of its checks that it passed."""
        traps = [" ".join(part.words) for part in self.found if part.words[:1] == ("trap",)]
        leaves = any(part.words[:2] == ("exit", "0") for part in self.found)
        trapped = traps and (leaves or any(map(_LEAVES_WITH_0.search, traps)))
        return bool(trapped) or self._returns() or any(part.unclear for part in self.found)

    def _returns(self) -> bool:
        """Whether it has a ``return`` outside a function, where bash knows none."""
        return any(p.words[:1] == ("return",) and not p.in_function for p in self.found)

    def _leaves_by_itself(self) -> bool:
        """Whether the line can end with a code that is not one of its commands'."""
        return any(part.words[:1] in (("exit",), ("return",), ("false",)) for part in self.found)

    def _waits(self) -> bool:
        """Whether it asks how something ended that it left running: ``wait $p``. A server
        that it stopped by itself may end with any code."""
        programs = {word for part in self.found for word in part.words[:1]}
        return "wait" in programs and "kill" not in programs

    def _unended(self, failed: frozenset[int], code: int) -> tuple[frozenset[int], str]:
        """Those of *failed* whose code says that they never ran to an end, and why."""
        if code == _TIMED_OUT:
            timed = {k for k, part in enumerate(self.found) if part.timed}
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
    if not command.strip():
        return None
    cut = cut_line(command)
    found = with_scripts(cut) if cut is not None else None
    if found is None:
        return _uncut(command)
    folders = folders_of(found, root)
    checks: dict[int, CheckName] = {}
    plain: set[CheckName] = set()
    for k, part in enumerate(found):
        plainly = plainly_a_check(bare(part.words))
        # A server in the background is there for the check after it.
        if _is_check(part) and (plainly or not (part.background or part.depth)):
            checks[k] = _name(part, folders[k])
            plain |= {checks[k]} if plainly else set()
    if not checks:
        return None
    known = _known(found, folders, root) if root is not None else {}
    return CheckLine(checks, tuple(found), frozenset(plain), known)


def holds_a_plain_check(part: Part) -> bool:
    """Whether *part* is a test, a build, a lint or a type check, or a shell that runs one."""
    found = with_scripts([part]) or []
    return any(_is_check(inner) and plainly_a_check(bare(inner.words)) for inner in found)


def _known(found: Sequence[Part], folders: Sequence[str], root: Path) -> dict[int, bool]:
    """The commands of a line that has run whose end the folder tells: a ``cd`` to one that
    is there, and the question of an ``if`` for a file that is not and that no other
    command names."""
    known: dict[int, bool] = {}
    for k, part in enumerate(found):
        words = part.words
        if words[:1] == ("cd",) and len(words) == 2:
            to = folder_inside(folders[k], words[1], root)
            if not UNREAD_NAME.search(to) and (root / to).is_dir():
                known[k] = True
        elif part.condition and words[:1] in (("[",), ("test",)) and words[1:2] in _FOR_A_FILE:
            file = words[2] if len(words) > 2 else ""
            alone = not any(file in w for n, p in enumerate(found) if n != k for w in p.words)
            path = root / folders[k] / file
            if file and alone and not UNREAD_NAME.search(str(path)) and not path.exists():
                known[k] = False
    return known


def _uncut(command: str) -> CheckLine | None:
    """A line with a ``case`` or a function, say: the checks that can be made out in
    it, so that they can pass by themselves later, or the line when there are none.
    None when what stands before its first quote says that it is no check."""
    texts = [command]
    if _SHELL_SCRIPT.search(command):  # `bash -c "…"`
        texts.append(re.sub("['\"]", ";", command))
    for text in texts:
        pieces = (part for piece in _PIECES.split(text) for part in parts(piece) or ())
        checks = (part for part in pieces if plainly_a_check(bare(part.words)))
        if names := {_name(part, "") for part in checks if _is_check(part)}:
            return CheckLine(dict(enumerate(sorted(names))), plain=frozenset(names))
    # `git commit -m 'Don't cut'`: only the quote is wrong.
    begins = (parts(piece) or () for piece in _PIECES.split(re.split("['\"]", command)[0]))
    first = [part for piece in begins for part in piece if part.words]
    if first and not any(_is_check(part) for part in first):
        return None
    return CheckLine({0: (" ".join(command.split()),)})


_CODE = r"\$(?:\?|\{PIPESTATUS\[0\]\})"
#: ``; echo <text>$?<text>`` at the end of a line, with nothing in it that the shell
#: would turn into something else.
_PRINTS_CODE = re.compile(
    r"(?:;|\n)\s{0,40}(?P<echo>echo[ \t]+"
    rf"(?P<said>(?:\"(?:[^\"\\$`]|{_CODE})*\"|'[^'\\$]*'|[\w.,:=/+%@!^-]|{_CODE}|[ \t])+))\s*\Z"
)


def printed_code(command: str, printed: str) -> tuple[str, int] | None:
    """The exit code that *command* printed in its last line, and the command as one that
    ends with that code instead of printing it; None when it did not.

    *printed* is its standard output. ``npm test; echo "exit=$?"`` that printed
    ``exit=1`` last is ``npm test; exit $?`` with code 1. So whose code it is follows
    from the line as ever: ``npm test | tail; echo $?`` prints ``tail``'s.
    """
    found = _PRINTS_CODE.search(command)
    if found is None:
        return None
    shape = _printed_shape(found["said"])
    last = printed.rstrip().rpartition("\n")[2].strip()
    number = re.fullmatch(shape[0], last) if shape is not None else None
    if shape is None or number is None:
        return None
    return f"{command[: found.start('echo')]}exit {shape[1]}", int(number[1])


#: The same anywhere in a line, up to the sign that ends the command.
_PRINTS_A_CODE = re.compile(
    r"(?:;|\n|&&|\|\|)\s{0,40}(?P<echo>echo[ \t]+"
    rf"(?P<said>(?:\"(?:[^\"\\$`]|{_CODE})*\"|'[^'\\$]*'|[\w.,:=/+%@!^-]|{_CODE}|[ \t])+))"
    r"(?=\s*(?:;|\n|&&|\|\||[)}]|\Z))"
)


def printed_codes(command: str, printed: str) -> list[tuple[str, int]]:
    """Every exit code that *command* printed of itself, in order: the part of the line that
    ended with it, as :func:`printed_code` has it, and the code.

    ``npm test; echo "t=$?"; npm run lint; echo "l=$?"`` that printed ``t=1`` and ``l=0`` is
    ``npm test; exit $?`` with 1, and all of it up to the lint with 0. A group that is open
    there stays open in the part, which is read all the same. A number that fits
    more places than one is not known, and neither is one whose text the program under it
    printed too: there have to be as many such lines as commands that print one. One in a
    loop is of one time round, and says nothing of the others.
    """
    echoes = [
        (before, *asks)
        for found in _PRINTS_A_CODE.finditer(command)
        if (asks := _printed_shape(found["said"])) is not None
        and not _in_a_loop(before := command[: found.start("echo")])
    ]
    lines = [line.strip() for line in printed.splitlines()]
    numbers = {
        shape: [int(hit[1]) for line in lines if (hit := re.fullmatch(shape, line))]
        for _, shape, _ in echoes
    }
    asked = Counter(shape for _, shape, _ in echoes)
    codes: list[tuple[str, int]] = []
    for before, shape, code in echoes:
        if asked[shape] != len(numbers[shape]):
            continue
        number = numbers[shape].pop(0)
        asked[shape] -= 1
        codes.append((f"{before}exit {code}", number))
    last = printed_code(command, printed)
    return codes if last is None or last in codes else [*codes, last]


def _in_a_loop(before: str) -> bool:
    """Whether the line has a loop open at the end of *before*."""
    signs = [sign for part in parts(before) or () for sign in signs_of(part)]
    return sum(sign in ("for", "while", "until") for sign in signs) > signs.count("done")


def _printed_shape(said: str) -> tuple[str, str] | None:
    """The line that ``echo`` prints of these words, with a number for the code it names,
    and that code as the line has it; None when it names none, or two."""
    try:
        words = shlex.split(said)
    except ValueError:
        return None
    text = " ".join(words).strip()
    codes = re.findall(_CODE, text)
    if len(codes) != 1 or re.fullmatch(r"-[neE]+", words[0]):
        return None
    before, after = text.split(codes[0])
    return rf"{re.escape(before)}([0-9]{{1,3}}){re.escape(after)}", codes[0]


def folders_of(found: Sequence[Part], root: Path | None) -> list[str]:
    """The folder each command runs in, as the ``cd`` before it says; "" is *root*."""
    here, earlier = "", ""
    # Where the shell was at every group that is still open; None for a `case`, where the `)`
    # behind a pattern ends none.
    outer: list[str | None] = []
    folders: list[str] = []
    for part in found:
        if "esac" in part.led and outer[-1:] == [None]:
            outer.pop()
        outer.extend(here for _ in part.opens)
        folders.append(here)
        words = part.words
        if words[:1] in (("cd",), ("pushd",)):
            to = next((w for w in reversed(words[1:]) if w == "-" or not w.startswith("-")), "~")
            here, earlier = earlier if to == "-" else folder_inside(here, to, root), here
        elif words[:1] == ("popd",):
            here, earlier = earlier, here
        if words[:1] == ("case",):
            outer.append(None)
        for bracket in part.closes:
            if outer[-1:] == [None]:
                continue
            before = outer.pop() if outer else here
            here = before if bracket == ")" and before is not None else here
    return folders


def folder_inside(here: str, to: str, root: Path | None) -> str:
    """*to* from *here*, relative to *root* when it is in there."""
    # `cd ~` is no folder of the one before it.
    path = os.path.normpath(to if to[:1] == "~" else os.path.join(here, to))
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
    if words[0] == "yarn" and first in ("", "ci"):
        return not first  # yarn has no `ci`: it runs the script of that name
    return first in _INSTALLS


def _name(part: Part, folder: str) -> CheckName:
    words = bare(part.words)
    if len(words) > 2 and words[0] in _SCRIPT_RUNNERS and words[1] == "run":
        del words[1]  # `npm run test` is `npm test`
    rest = (*(w for w in words[1:] if not _PRINT_FLAGS.match(w)), *part.fed)
    name = (words[0], *(("-",) if given_code(words) and rest[:1] != ("-",) else ()), *rest)
    return ("cd", folder, *name) if folder else name


def _in_its_folder(name: CheckName) -> tuple[str, CheckName]:
    """The folder of a check, and the check by itself."""
    return (name[1], name[2:]) if name[0] == "cd" else ("", name)


def inline_program(name: CheckName) -> str | None:
    """The interpreter of a check whose code stands on its command line, else None.

    Such a check has no name to know it by: mended, it has another text, and nobody
    will run the first one again."""
    words = name[2:] if name[0] == "cd" else name
    return words[0] if words[1:2] == ("-",) and INTERPRETERS.match(words[0]) else None
