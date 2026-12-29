"""Commands that only look, so they are no change to the work (TD-5524).

A person asks "is my disk full?" and the model runs ``df -h``. The loop took
every shell command off the permission list (:mod:`tstd.shell_read_only`) for
a change, so it asked for a goal first, and the answer could end as "Needs
you". This is a second, wider reading for that one question. It allows
nothing: whether a command may run is still up to the permission rules.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Sequence
from itertools import pairwise, takewhile

from .policy_shell_words import program_name
from .shell_parts import Part, every_part
from .shell_read_only import reads_only
from .shell_read_only_args import SPECS, Spec

#: Programs that print and change nothing, whatever their options.
_LOOKS = frozenset(
    {":", "[", "arch", "basename", "cd", "cksum", "column", "comm", "cut", "df", "diff"}
    | {"dirname", "du", "echo", "expr", "fold", "free", "getconf", "groups", "head", "id"}
    | {"jq", "last", "lsb_release", "lsblk", "lscpu", "lsof", "lspci", "lsusb", "md5sum"}
    | {"nl", "nproc", "pgrep", "printenv", "printf", "ps", "pstree", "readlink", "realpath"}
    | {"seq", "sha1sum", "sha256sum", "shasum", "sleep", "sw_vers", "test", "tr", "true"}
    | {"top", "tty", "type", "uname", "uptime", "vm_stat", "vmstat", "w", "wc", "whereis", "which"}
    | {"who", "whoami"}
)
#: Those that show nothing of the work.
_SHOWS_NOTHING = frozenset(
    {":", "cd", "date", "echo", "expr", "printf", "pwd", "seq", "sleep", "true"}
)
#: Those that show the folder they run in when they name none.
_SHOWS_HERE = frozenset({"du", "find", "git", "ls", "rg"})
#: What makes ``grep`` go through folders, print nothing, and take its pattern from an option.
_WALKS = re.compile(r"-[a-zA-Z]*[rR]|--(dereference-)?recursive$")
_QUIET = re.compile(r"-[a-zA-Z]*q|--(quiet|silent)$")
_GIVES_PATTERN = re.compile(r"-[a-zA-Z]*[ef]$|--(regexp|file)(=|$)")
#: A file among the arguments of git, not a version: ``a.py``, ``HEAD~1:docs/a.md``.
_IN_GIT = re.compile(r"(?!-|.*\.\.(?!/))(?:[^:]*:)?(.*\.[a-zA-Z]\w*)")
#: Programs that look unless this is among their arguments. Short options can
#: be joined ("-uo") and long ones cut short ("--outp").
_LOOKS_WITHOUT: dict[str, re.Pattern[str]] = {
    "date": re.compile(r"(^| )(-[ujnR]*s|--s)|^(-u |--u\S* )?\d{8}"),
    "dmesg": re.compile(r"(^| )-(\w*[cCDEn]|-(cl|con|read))"),
    "hostname": re.compile(r"."),
    "journalctl": re.compile(r"(^| )--(va|ro|fl|syn|rel|sm|cursor-f)"),
    "nvidia-smi": re.compile(r"(^| )-(?!L( |$)|q( |$)|-query|-format|-list)"),
    "sort": re.compile(r"(^| )(-\w*o|--o|--comp)"),
}
#: Programs that look only with one of these as their first argument.
_LOOKS_WITH: dict[str, frozenset[str]] = {
    "brew": frozenset({"list", "info", "outdated"}),
    "command": frozenset({"-v", "-V"}),
    "docker": frozenset({"ps", "images", "info", "inspect", "logs", "version"}),
    "npm": frozenset({"ls", "list", "outdated", "view"}),
    "pip": frozenset({"list", "show", "freeze"}),
    "systemctl": frozenset(
        {"cat", "is-active", "is-enabled", "is-failed", "list-timers", "list-units", "show"}
        | {"list-unit-files", "status"}
    ),
}
#: Programs whose ``-v`` or ``-V`` asks for the version. To ``ctest`` it means "say more".
_SHORT_VERSION = frozenset({"node", "npm", "npx", "php", "pnpm", "python", "python3", "yarn"})


#: What an ``awk`` program needs to write a file or start another program.
_AWK_WRITES = re.compile(r"\bprintf?\b[^;}\n]*>|(?<!\|)\|(?!\|)|\bsystem\s*\(|@")
#: The parts of one in which a sign means nothing: a text, a pattern, a comment. A pattern
#: stands where a value may begin: ``$1 / 2 > 3`` divides.
_AWK_TEXT = re.compile(
    r"\"(?:\\.|[^\"\\\n])*\"|((?:^|[(,~!{};&|\n])[ \t]*)/(?:\\.|[^/\\\n])+/"
    r"|#[^\n]*|\\\n|(?<=,)\s*\n"
)
_AWK_OPTIONS = re.compile(r"-([Fv].+|-(csv|posix|re-interval|traditional))$")
#: A ``sed`` script that only picks, deletes or replaces lines on their way out.
_SED_LINE = r"(?:\d+|\$|/(?:\\.|[^/\\\n])*/I?)"
_SED_COMMAND = (
    rf"(?:{_SED_LINE}(?:,[+~]?{_SED_LINE})?\s*!?\s*)?"
    r"(?:[=dDgGhHlnNpPqx]|s([/|#,:])(?:\\.|(?!\1)[^\\\n])*\1(?:\\.|(?!\1)[^\\\n])*\1[gpI\d]*)"
)
_SED_LOOKS = re.compile(rf"\s*{_SED_COMMAND}\s*")
_SED_OPTIONS = re.compile(r"-([nErsuz]+|-(quiet|silent|regexp-extended|separate|null-data))$")


def looks_only(command: str) -> bool:
    """True when every command *command* can run only looks."""
    found = every_part(command)
    if not found:
        return False
    return all(not part.writes and part_looks(part) for part in found)


def part_looks(part: Part) -> bool:
    """Whether one command of a line only looks, wherever its output goes."""
    if not part.words:
        return True
    words = [program_name(part.words[0]), *part.words[1:]]
    return _looks(words) or reads_only(shlex.join(words))


def part_shows(part: Part) -> bool:
    """Whether one command of a line reads, lists or searches: ``ls``, not ``echo``."""
    if not part.words or program_name(part.words[0]) in _SHOWS_NOTHING:
        return False
    return part_looks(part)


def places_shown(part: Part) -> tuple[str, ...]:
    """The files and folders one command of a line shows, as its words name them: ``.``
    for the one it runs in. A pattern or a number among its words is no file."""
    if not part_shows(part):
        return ()
    program, args = program_name(part.words[0]), part.words[1:]
    if program == "find":
        named = list(takewhile(lambda word: not word.startswith(("-", "(", "!", "\\")), args))
    elif program == "git":
        command = next((word for word in args if not word.startswith("-")), "")
        if command not in ("diff", "show", "status"):
            return ()  # `git log` shows no file
        files = args[args.index("--") + 1 :] if "--" in args else ()
        named = list(files) or [m[1] for m in map(_IN_GIT.fullmatch, args) if m]
    else:
        named = [word for word in _operands(program, args) if not word.isdigit()]
    named += [part.source] if part.source else []  # `cat < page.html`
    here = program in _SHOWS_HERE or (program == "grep" and any(map(_WALKS.match, args)))
    return tuple(named) or ((".",) if here and part.joint != "|" else ())


def answers_by_code(part: Part) -> bool:
    """Whether one command of a line says what it found with its exit code alone."""
    program = program_name(part.words[0]) if part.words else ""
    return program in ("grep", "rg") and any(map(_QUIET.match, part.words[1:]))


def _operands(program: str, args: Sequence[str]) -> list[str]:
    """The words that are no option, nor the value or the pattern of one."""
    spec = SPECS.get(program, Spec())
    valued = {f"-{letter}" for letter in spec.value_short} | {f"--{n}" for n in spec.value_long}
    searches = program in ("grep", "rg", "sed")
    if program in ("awk", "gawk", "mawk", "nawk"):  # its program stands first, as a pattern does
        searches, valued = True, {"-F", "-v"}
    found: list[str] = []
    skip, pattern = False, searches
    for word in args:
        if skip:
            skip = False
        elif word.startswith("-"):
            gives = searches and _GIVES_PATTERN.match(word) is not None
            pattern = pattern and not gives
            skip = word in valued or (gives and "=" not in word)
        else:
            found.append(word)
    return found[1:] if pattern else found


def _looks(words: Sequence[str]) -> bool:
    program, *rest = words
    if program in _LOOKS:
        return True
    if rest == ["--version"] or (rest in (["-v"], ["-V"]) and program in _SHORT_VERSION):
        return True
    if program in _LOOKS_BY:
        return _LOOKS_BY[program](rest)
    without = _LOOKS_WITHOUT.get(program)
    if without is not None:
        return not without.search(" ".join(rest))
    return bool(rest) and rest[0].partition("=")[0] in _LOOKS_WITH.get(program, frozenset())


def _awk_looks(args: Sequence[str]) -> bool:
    k = 0
    while k < len(args) and args[k].startswith("-"):
        if args[k] not in ("-F", "-v") and not _AWK_OPTIONS.match(args[k]):
            return False  # `-f` runs a file, `-i inplace` writes one
        k += 2 if args[k] in ("-F", "-v") else 1
    if k >= len(args):
        return False
    # What follows the program is a file for awk, `-i` too.
    signs = _AWK_TEXT.sub(lambda text: text[1] or " ", args[k])
    return not (_AWK_WRITES.search(args[k]) or _AWK_WRITES.search(signs) or '"' in signs)


def _sed_looks(args: Sequence[str]) -> bool:
    scripts: list[str] = []
    operands: list[str] = []
    rest = iter(args)
    for word in rest:
        if word == "--":
            operands += rest
        elif re.fullmatch(r"-[nErsuz]*e|--expression", word):
            scripts.append(next(rest, ""))
        elif word == "-" or not word.startswith("-"):
            operands.append(word)
        elif not _SED_OPTIONS.match(word):
            return False  # `-i` edits, `-f` runs a file, wherever it stands (TD-5605)
    scripts = scripts or operands[:1]
    pieces = [piece for script in scripts for piece in re.split(r"[;\n]", script) if piece.strip()]
    return bool(pieces) and all(_SED_LOOKS.fullmatch(piece) for piece in pieces)


def _uniq_looks(args: Sequence[str]) -> bool:
    """``uniq in out`` writes the second one."""
    named = [w for before, w in pairwise(("", *args)) if before not in ("-f", "-s", "-w")]
    return sum(not word.startswith("-") for word in named) < 2


def _ip_looks(args: Sequence[str]) -> bool:
    """``ip addr``, ``ip -br a show dev eth0``."""
    if any(re.match(r"-(b$|ba|fo|n$|net|a$|al)", word) for word in args):
        return False  # from a file, by force, in another network
    said = [word for word in args if not word.startswith("-")]
    return bool(said) and (len(said) < 2 or said[1] in ("get", "list", "ls", "lst", "sh", "show"))


_LOOKS_BY: dict[str, Callable[[Sequence[str]], bool]] = {
    **dict.fromkeys(("awk", "gawk", "mawk", "nawk"), _awk_looks),
    "ip": _ip_looks,
    "sed": _sed_looks,
    "uniq": _uniq_looks,
}
