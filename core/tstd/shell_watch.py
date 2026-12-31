"""How each check of a command line ended, as the shell that ran the line knows (TD-5590).

``npm test 2>&1 | tail -5`` ends with ``tail``'s code, ``npm test || true`` with 0, and
``npm test; ls`` with that of ``ls``. bash knows better: it keeps the code of every
command it has just run. So a line that holds a test, a build, a lint or a type check
among other commands runs in a bash that writes those codes to a small file, and the
result says of each check what the line's own code does not:

    exit code: 0
    exit code 1 from: npm test

and ``did not run: npm test`` of one that never began, where that code leaves it open or
would pass for its.

The agent's command is run as it was written, by the same shell and with the same
processes: bash reads the file before the command (``BASH_ENV``), which sets a ``DEBUG``
trap, and that is all that differs. The file lies outside the project and is gone when
the command has ended. A line that could tell the difference (it sets traps of its own,
or prints what it runs) is not watched, nor one with functions, and neither is what no
bash runs: a container of an unattended run, Windows, a computer without bash, or with one
older than 5 (macOS).
What the line says of itself holds there (:mod:`tstd.check_commands`).

What bash writes is one record for each command it begins: which shell, the codes of the
pipe that ended before it, the folder, and the command. So the code of ``npm test`` stands
in the record after the pipe it is in, at its place in that pipe. A group in ``( )`` has no
record in the shell it stands in, though it leaves a code there: the first record of its
own shell has the codes from before it.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shlex
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from operator import itemgetter
from pathlib import Path

from .check_commands import (
    UNREAD_NAME,
    CheckName,
    Reading,
    folder_inside,
    folders_of,
    holds_a_plain_check,
    read_line,
)
from .command_runners import bare
from .host_shell import host_shell
from .line_ends import CLOSES, KEYWORDS, OPENS, closed, inner_of, line_tokens
from .policy_shell_words import program_name
from .shell_parts import Part, as_bash, parts

_log = logging.getLogger(__name__)

#: A shell stops writing after this many commands: a loop that waits for a server has
#: thousands. Nothing is said then of what that shell ran.
MAX_COMMANDS = 2000
#: The same for the commands of functions (a sourced file has them), which are counted and
#: not written down. A long loop in one takes ten times as long when it is watched, and so
#: many cost less than half a second.
MAX_IN_FUNCTIONS = 20_000
#: A command longer than this is cut, and not known again.
MAX_COMMAND_CHARS = 1000
#: No more than this is read of what a line wrote.
MAX_LOG_BYTES = 4_000_000

#: A line that would see the difference: it sets or prints traps, or prints what it runs,
#: or what the shell has of functions, variables and options.
_WOULD_SEE = re.compile(
    r"\btrap\b|\bBASH_(?:COMMAND|ENV)\b|\$-|\$\{-|\bset\s+[-+]\w*[xvT]"
    r"|\bset\s+[-+]o\s+(?:xtrace|verbose|functrace)|\bextdebug\b"
    r"|\b(?:declare|typeset)\s+-\w*[fFp]|\bcompgen\b|\bSHELLOPTS\b|\bshopt\s+-\w*o"
    r"|\bset(?:\s+[-+]o)?\s*(?:[;&|)\n]|\Z)"
)
#: A line that leaves something running. A shell in the background gets no trap for its end:
#: with one it would stay beside its last command, which `kill $!` is meant for.
_LEAVES_RUNNING = re.compile(r"(?<![&>|<])&(?![&>])")

#: What bash reads before the command. A line's wrappers (a memory limit, the sandbox) are
#: shells too, and pass it on. Its variables are arrays, which no program is given, after
#: ``set -a`` neither.
_SCRIPT = """\
if [[ $BASH_EXECUTION_STRING == {command} ]]; then
if ((BASH_VERSINFO[0] < 5)); then
unset BASH_ENV
else
__tst_first=$_
declare -a __tst_file=({file}) __tst_shell=($BASHPID) __tst_deep=(0) __tst_n=(0)
declare -a __tst_in=(0) __tst_last
unset BASH_ENV
__tst_ran() {{
local IFS=' ' what=$1
shift
if ((BASH_SUBSHELL > __tst_deep)); then
__tst_deep=$BASH_SUBSHELL __tst_shell+=.$BASHPID __tst_n=0
{in_groups}
fi
((__tst_n += 1))
if [[ $what == cut || ! -e $__tst_file ]] || ((__tst_n > {most})); then
trap - DEBUG
what=cut
fi
[[ ! -e $__tst_file ]] || printf '%s\\0' "$__tst_shell" "$__tst_n" "$what" "$*" "$PWD" \\
"${{BASH_COMMAND:0:{chars}}}" "$__tst_shell/$__tst_n" >> "$__tst_file"
}} 2> /dev/null
trap '__tst_ran end' EXIT
set -T
trap '__tst_last=${{__tst_first-$_}} __tst_codes=("${{PIPESTATUS[@]}}"); unset __tst_first
if [[ -z ${{FUNCNAME-}} ]]; then __tst_ran ran "${{__tst_codes[@]}}"
elif ((++__tst_in > {inside})); then __tst_ran cut; fi; : "$__tst_last"' DEBUG
fi
fi
"""

#: What stands in the result for each code: `exit code 1 from: npm test`.
_SAYS = re.compile(r"^(?:exit code (?P<code>\d{1,3}) from|did not run): (?P<text>.+)$")
_STREAMS = "\u2500\u2500 "

#: Programs that read all of what they are given, so a check in front of them ends as it
#: would alone. `head` stops when it has enough, and the check with it.
_READS_ALL = frozenset(
    {"awk", "cat", "column", "cut", "egrep", "expand", "fgrep", "fold", "gawk", "grep", "mawk"}
    | {"nl", "paste", "rev", "rg", "sed", "sort", "tac", "tail", "tee", "tr", "ts", "uniq", "wc"}
)
_SEARCHES = frozenset({"egrep", "fgrep", "grep", "rg"})
#: `grep -q`, `sed 5q` and `awk '{ exit }'` stop early too.
_STOPS_EARLY = {
    **dict.fromkeys(_SEARCHES, re.compile(r"^(?:-\w*[qmlL]|--(?:quiet|silent|max|files)).*")),
    "sed": re.compile(r"(?:.*[^A-Za-z\\])?\d*[qQ](?:[^A-Za-z].*)?", re.S),
    **dict.fromkeys(("awk", "gawk", "mawk"), re.compile(r".*\bexit\b.*", re.S)),
}


#: A command with a shell of its own among its words.
_INNER = re.compile(r"\$\(|`|[<>]\(")
#: What stands before a command and is no part of what bash says that it runs.
_NOT_ITS_OWN = KEYWORDS | {"!", "time", "-p", "{", "("}


@dataclass(frozen=True)
class _Record:
    """A command that a shell of the line began, or the end of that shell."""

    shell: str
    #: "ran", or "cut" where the shell stopped writing.
    what: str
    #: The codes of the pipe that ended before it.
    codes: tuple[int, ...]
    folder: str
    command: str


@dataclass(frozen=True)
class _Place:
    """Where in the line a check stands: in which pipe, and in which folder."""

    part: Part
    #: The commands before and after it in its pipe; None is a group.
    before: tuple[Part | None, ...]
    after: tuple[Part | None, ...]
    #: Those that read what the groups print that it stands in.
    beyond: tuple[Part | None, ...]
    #: As the line has it: ``$dir`` may be another one each time round.
    folder: str
    #: The line went on without it.
    background: bool


@dataclass
class _Pipe:
    """Commands with `|` between them, or one alone, by their places in the line. A word
    like ``(`` or ``for`` is a group or a loop, whose commands have pipes of their own."""

    stands: list[int | str]
    #: The pipe that its group stands in, and where.
    outer: _Pipe | None = None
    at: int = 0
    #: The line went on without it.
    background: bool = False

    @property
    def shells_only(self) -> bool:
        """``(cd web; ls)`` or ``{ ls; } | (cat)``: it leaves codes and no record."""
        groups = [k for k in self.stands if isinstance(k, str)]
        return len(groups) == len(self.stands) and ("(" in groups or len(groups) > 1)

    @property
    def beyond(self) -> list[int | str]:
        """What reads the output of the groups that it stands in."""
        if self.outer is None:
            return []
        return [*self.outer.stands[self.at + 1 :], *self.outer.beyond]


@dataclass(frozen=True)
class _Shell:
    """One of the shells of the line: what it began, where in the file that stands, and
    where the shells that it started begin."""

    begun: list[_Record]
    at: list[int]
    children: list[tuple[int, _Record]]
    #: Something in this line runs beside it, and a group of it stands alone.
    beside: bool
    alone: bool

    def codes_after(self, first: int, last: int, own_shells: bool) -> tuple[int, ...] | None:
        """The codes of the pipe whose commands are the records *first* to *last*, None when
        that is not known. *own_shells*: the pipe starts shells itself."""
        if last + 1 >= len(self.begun) or self.begun[last + 1].what == "lost":
            return None
        between = [
            record.codes for at, record in self.children if self.at[first] < at < self.at[last + 1]
        ]
        if between and not own_shells and not self.beside:
            return between[0]
        return None if between and self.alone else self.begun[last + 1].codes


@dataclass(frozen=True)
class _Run:
    """One run of a check: the command as the line has it and with the folder it ran in,
    and its code, None when nobody can tell it."""

    at: int
    text: str
    here: str
    code: int | None


class ShellWatch:
    """One command that runs watched: make it, run it with :attr:`at` as ``BASH_ENV``,
    and ask how its checks ended."""

    def __init__(
        self,
        command: str,
        root: Path | None,
        found: list[Part],
        script: str,
        folder: Path | None = None,
    ) -> None:
        self._command, self._root, self._found = command, root, found
        #: A background job reads it, and not the call that began the command.
        self.kept = False
        descriptor, name = tempfile.mkstemp(prefix="tst-shell-", dir=folder)
        self.path = Path(name)
        #: The same file as the command finds it: *folder* is the ``/tmp`` of a closed-off
        #: space (TD-5592).
        self.at = name if folder is None else f"/tmp/{self.path.name}"
        text = script.format(
            command=shlex.quote(command),
            file=shlex.quote(self.at),
            in_groups="" if _LEAVES_RUNNING.search(command) else "trap '__tst_ran end' EXIT",
            most=MAX_COMMANDS,
            inside=MAX_IN_FUNCTIONS,
            chars=MAX_COMMAND_CHARS,
        ).encode()
        self._begins = len(text)
        with os.fdopen(descriptor, "wb") as file:
            file.write(text)

    def says(self, code: int | None) -> str:
        """What the result of the command has to say of its checks beside *code*, once it
        has ended, and the file is gone. Never raises: a line for each code or ""."""
        try:
            with open(self.path, "rb", opener=_no_other) as file:
                file.seek(self._begins)
                written = file.read(MAX_LOG_BYTES + 1)
            if not written or len(written) > MAX_LOG_BYTES:
                return ""
            beside = _LEAVES_RUNNING.search(self._command) is not None
            records = _records(written)
            codes = _codes(self._found, records, self._root, beside)
            bashs = as_bash(self._command)
            line = read_line(bashs, self._root)
            known = line.read(code) if line is not None and code is not None else Reading()
            # Without a word from here, `npm test &> log` is not read as bash has it.
            says = [
                f"exit code {number} from: {text}"
                for text, number in codes
                if bashs != self._command or not _is_known(known, code, text, number, self._root)
            ]
            if not beside:
                taken = known.passed | known.failed | known.hidden
                says += [
                    f"did not run: {text}"
                    for text in _never_ran(self._found, records, self._root)
                    if taken & names_of(text, self._root)
                ]
            return "\n".join(says)
        except Exception:
            _log.exception("could not read how the checks of a command ended")
            return ""
        finally:
            self.close()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.path.unlink()


def _no_other(path: str, flags: int) -> int:
    """Open what a command wrote. In a closed-off space's ``/tmp`` it could put a link there
    or a pipe that nobody writes to."""
    more = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    return os.open(path, flags | more)


def watch_line(
    command: str, root: Path | None, env: Mapping[str, str], folder: Path | None = None
) -> ShellWatch | None:
    """*command* made ready to run watched, or None when there is nothing to learn, or
    nobody to learn it from. *env* is what it will run with, and *folder* the ``/tmp`` of the
    closed-off space it will run in."""
    if sys.platform == "win32" or program_name(host_shell()) != "bash" or env.get("BASH_ENV"):
        return None
    if "\0" in command or _WOULD_SEE.search(command):
        return None
    ran, line = as_bash(command), read_line(command, root)
    found = parts(ran)
    if found is None or line is None or not line.plain:
        return None
    if len(found) < 2 and ran == command:
        return None  # its code is the line's
    if _has_functions(command, found):
        return None
    try:
        return ShellWatch(command, root, found, _SCRIPT, folder)
    except OSError as e:
        _log.warning("a command runs without a word on its checks: %s", e)
        return None


def _has_functions(command: str, found: Sequence[Part]) -> bool:
    """Whether the line has a function, which is no command where it stands: ``f() { ls; }``
    or ``function f``. Its ``)`` ends nothing."""
    for part in found:
        if "function" in part.led:
            return True
        name = part.words[0] if len(part.words) == 1 and ")" in part.closes else ""
        if name and re.search(rf"{re.escape(name)}\s*\(\s*\)", command):
            return True
    return closed(found, 0, whole=True)[1]


def names_of(text: str, root: Path | None) -> frozenset[CheckName]:
    """The checks of *text*, which bash ran, by name."""
    line = read_line(as_bash(text), root)
    return line.names if line is not None else frozenset()


def shell_codes(output: str) -> list[tuple[str, int | None]]:
    """What the result *output* of a shell call says of single checks: the check as a
    command line, and its code, None when it did not run."""
    said: list[tuple[str, int | None]] = []
    for line in output.splitlines():
        if line.startswith(_STREAMS):
            return said
        if found := _SAYS.match(line):
            said.append((found["text"], int(found["code"]) if found["code"] else None))
    return []  # no result of a command


def _records(written: bytes) -> list[_Record]:
    """What the shells wrote; none of it when two of them wrote into each other."""
    fields = written.decode("utf-8", "replace").split("\0")
    records = []
    for at in range(0, len(fields) - 7, 7):
        shell, number, what, codes, folder, command, sign = fields[at : at + 7]
        if sign != f"{shell}/{number}" or not re.fullmatch(r"[\d ]*", codes):
            return []
        records.append(_Record(shell, what, tuple(map(int, codes.split())), folder, command))
    return records


def _codes(
    found: Sequence[Part], records: Sequence[_Record], root: Path | None, beside: bool
) -> list[tuple[str, int]]:
    """The checks of the line that ran, each as a command line from the project's folder,
    and how it ended, in the order they did."""
    places = _places(found, root)
    alone = any(pipe.shells_only for pipe in _pipes(found, range(len(found))))
    shells: dict[str, list[tuple[int, _Record]]] = {}
    for at, record in enumerate(records):
        shells.setdefault(record.shell, []).append((at, record))
    cut = [shell for shell, its in shells.items() if its[-1][1].what == "cut"]
    if records and records[0].shell in cut:
        return []  # what the rest of the line did, nobody knows
    runs: list[_Run] = []
    for shell, its in shells.items():
        whole = not any(f"{shell}.".startswith(f"{other}.") for other in cut)
        begun = _begun([record for _, record in its])
        inner = (its[0] for name, its in shells.items() if name.rpartition(".")[0] == shell)
        here_ran = _Shell(
            begun, [at for at, _ in its], sorted(inner, key=itemgetter(0)), beside, alone
        )
        for n, ((at, _), record) in enumerate(zip(its, begun, strict=False)):
            if record.what == "exit":
                continue
            here = folder_inside("", record.folder, root)
            stands = places.get(_key(record.command), [])
            if len({place.folder for place in stands}) > 1:
                there = (place.folder for place in stands)
                stands = [
                    place
                    for place, folder in zip(stands, there, strict=True)
                    if folder == here or UNREAD_NAME.search(folder)
                ]
            stands = [p for p in stands if _codes_at(p, here_ran, n)] or stands
            codes = {_code_at(place, here_ran, n) for place in stands}
            named = {p.folder if UNREAD_NAME.search(p.folder) else here for p in stands}
            texts = {_from(folder, record.command) for folder in named}
            code = codes.pop() if len(codes) == len(texts) == 1 and whole else None
            runs += [_Run(at, text, _from(here, record.command), code) for text in texts]
    return _last_runs(sorted(runs, key=lambda run: run.at))


def _never_ran(found: Sequence[Part], records: Sequence[_Record], root: Path | None) -> list[str]:
    """The checks of the line that no shell of it began, each as a command line."""
    if not records or any(
        record.what == "cut" or len(record.command) >= MAX_COMMAND_CHARS for record in records
    ):
        return []
    line = {_of(part) for part in found}
    ran = {_key(record.command) for record in records}
    # What bash has in other words than the line could be the check.
    unknown = "\n".join(_program(r.command) for r in records if _key(r.command) not in line)
    never = [
        _from(place.folder, shlex.join(place.part.words))
        for key, stands in _places(found, root).items()
        for place in stands
        if key not in ran and place.part.words[0] not in unknown
    ]
    return [text for text in dict.fromkeys(never) if "\n" not in text]


def _last_runs(runs: Sequence[_Run]) -> list[tuple[str, int]]:
    """How each check ended that ran once or more: the one that failed in ``for d in a b; do
    (cd $d; npm test); done`` in its folder, and all of them as one when they passed."""
    checks: dict[str, dict[str, list[_Run]]] = {}
    for run in runs:
        checks.setdefault(run.text, {}).setdefault(run.here, []).append(run)
    ends: list[tuple[int, str, int]] = []
    for text, folders in checks.items():
        codes = {here: _ended([run.code for run in its], here) for here, its in folders.items()}
        ends += [(folders[here][-1].at, here, code) for here, code in codes.items() if code]
        if not any(codes.values()) and None not in codes.values():
            ends.append((max(its[-1].at for its in folders.values()), text, 0))
    return [(text, code) for _, text, code in sorted(ends) if "\n" not in text]


def _ended(codes: Sequence[int | None], command: str) -> int | None:
    """What the runs of one *command* come to, the latest last.

    One that passed at last after it had failed was tried again. With a ``$`` in it, it may
    be another check each time, so one that failed is enough, and which it was of the two
    in ``1, 0`` nobody can say. Nor what it says when the same one fails and passes by turns.
    """
    *before, last = codes
    if not any(before) and None not in before:
        return last
    if last == 0 and 0 not in before:
        return None if "$" in command or "`" in command else 0
    if "$" in command or "`" in command:
        return next((code for code in reversed(codes) if code), None)
    return last or None


def _begun(records: list[_Record]) -> list[_Record]:
    """*records* of one shell with those of its end marked. bash gives there the command
    that it began last once more, and once for each command of a trap that a script set
    for the end: without our own word for it nothing tells such a one from a run."""
    if records[-1].what == "end":
        return [*records[:-2], *(replace(record, what="exit") for record in records[-2:-1])]
    last = len(records) - 1
    while last and records[last - 1].command == records[-1].command:
        last -= 1
    return [*records[: last + 1], *(replace(r, what="lost") for r in records[last + 1 :])]


def _codes_at(place: _Place, shell: _Shell, n: int) -> tuple[int, ...] | None:
    """The codes that the pipe of *place* left, if the command that record *n* began can be
    the one there, going by what else of that pipe began and by how many codes it left."""
    around = [*place.before, None, *place.after]
    mine = len(place.before)
    simple = [k for k, part in enumerate(around) if part is not None or k == mine]
    first = n - simple.index(mine)
    last = first + len(simple) - 1
    if first < 0:
        return None
    pipe = shell.begun[first : last + 1]
    own_shells = len(simple) < len(around) or any(_INNER.search(r.command) for r in pipe)
    codes = shell.codes_after(first, last, own_shells)
    if codes is None or len(codes) != len(around):
        return None
    begun = zip(simple, pipe, strict=True)
    return codes if all(k == mine or _key(r.command) == _of(around[k]) for k, r in begun) else None


def _code_at(place: _Place, shell: _Shell, n: int) -> int | None:
    """The code of the command that record *n* began at *place*."""
    codes = None if place.background else _codes_at(place, shell, n)
    if codes is None:
        return None
    code, behind = codes[len(place.before)], codes[len(place.before) + 1 :]
    read = all(map(_read_all, place.after, behind)) and all(_read_all(p, 0) for p in place.beyond)
    return code if read or not code else None


def _read_all(part: Part | None, code: int) -> bool:
    """Whether *part*, which ended with *code*, read all that the check before it wrote."""
    program = program_name(part.words[0]) if part is not None and part.words else ""
    if part is None or program not in _READS_ALL:
        return False
    early = _STOPS_EARLY.get(program)
    if early is not None and any(map(early.fullmatch, part.words[1:])):
        return False
    return code == 0 or (code == 1 and program in _SEARCHES)


def _places(found: Sequence[Part], root: Path | None) -> dict[tuple[str, ...], list[_Place]]:
    """Where the checks of the line stand, by their words."""
    folders = folders_of(found, root)
    places: dict[tuple[str, ...], list[_Place]] = {}
    for pipe in _pipes(found, range(len(found))):
        stands = [_part(found, k) for k in pipe.stands]
        beyond = tuple(_part(found, k) for k in pipe.beyond)
        for n, k in enumerate(pipe.stands):
            if isinstance(k, str) or not holds_a_plain_check(found[k]):
                continue
            if bare(found[k].words)[:1] == ["eval"]:
                continue  # its own commands come after it, not its code (TD-5608)
            before, after = tuple(stands[:n]), tuple(stands[n + 1 :])
            place = _Place(found[k], before, after, beyond, folders[k], pipe.background)
            places.setdefault(_of(found[k]), []).append(place)
    return places


def _part(found: Sequence[Part], k: int | str) -> Part | None:
    return None if isinstance(k, str) else found[k]


def _pipes(found: Sequence[Part], span: range) -> list[_Pipe]:
    """The pipes among the commands of *span*, and those among their words."""
    pipes: list[_Pipe] = []
    open_now = [_Pipe([])]
    for token in [*line_tokens(found, span), ";"]:
        now = open_now[-1]
        if isinstance(token, int):
            k = token if token >= 0 else ~token
            words = _pipes(found, inner_of(found, k)) if inner_of(found, k) else []
            # (`$( … )` itself comes as a group round its commands.)
            pipes += [pipe for pipe in words if pipe.outer or pipe.stands != ["("]]
            if found[k].words[:1] != ("case",):  # (which `case` itself came before)
                now.stands.append(k)
        elif token in OPENS:
            now.stands.append(token)
            open_now.append(_Pipe([], now, len(now.stands) - 1))
        elif token not in ("|", "!"):
            now.background = token == "&"
            pipes.append(now)
            open_now[-1] = _Pipe([], now.outer, now.at)
            if token in CLOSES and len(open_now) > 1:
                open_now.pop()
    return pipes


def _of(part: Part | None) -> tuple[str, ...]:
    """What a command is known by: its words, and what it is started with."""
    if part is None:
        return ()
    return (*(word for word in part.led if word not in _NOT_ITS_OWN), *part.words)


@lru_cache(maxsize=512)
def _key(command: str) -> tuple[str, ...]:
    """The same of a command as bash has it."""
    found = parts(as_bash(command))
    return _of(found[-1]) if found else ()


def _program(command: str) -> str:
    """The program of a command as bash has it, or all of it when it cannot be read. The
    commands in its words have records of their own."""
    found = [part for part in parts(as_bash(command)) or () if not part.depth]
    return " ".join(word for part in found for word in part.words[:1]) if found else command


def _from(folder: str, command: str) -> str:
    """*command* as a line of its own, which is how the result names it."""
    command = command.removesuffix(" 2>&1")
    return f"cd {shlex.quote(folder)} && {command}" if folder else command


def _is_known(known: Reading, code: int | None, text: str, number: int, root: Path | None) -> bool:
    """Whether the line's own *code* says already that *text* ended with *number*."""
    line = read_line(as_bash(text), root)
    said = line.read(number) if line is not None else Reading()
    return (
        said.passed <= known.passed
        and said.unended <= known.unended
        and (not said.failed or (said.failed == known.failed and number == code))
    )
