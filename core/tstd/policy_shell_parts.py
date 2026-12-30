"""Where a shell line can be cut so that each part runs by itself (TD-5593).

When some parts of a line ask and others don't, only those wait for the person, and the agent runs
the others without them. When none asks, the line asks nobody. For both a part must do the same
alone as it does in the line, so the line is cut only at ``;``, new lines, ``&&`` and ``||``. A part
with a pipe or a ``$( … )`` stays in one piece. A line is not cut at all where one part changes the
shell that the next one runs in (``cd x &&``, a variable, ``set -e``), or looks at how the one
before it ended (``$?``), nor with a group, a loop, a heredoc or a program left running in it.
Only a ``cd`` to the folder where the shell is anyway changes nothing (:func:`past_start`).
Nothing here allows or refuses a command.
"""

from __future__ import annotations

import os.path
import re
from dataclasses import dataclass, field

from .policy_shell import host_dialects
from .policy_shell_scan import Dialect, Scanner, Seg
from .policy_shell_words import peel_all, program_name, unquote

#: What changes the shell for the commands behind it, in ``sh``, bash, zsh and cmd.
_CHANGES_THE_SHELL = re.compile(
    r"\.|alias|bg|break|builtin|call|cd|chdir|command|continue|coproc|declare|disown|emulate|enable|"
    r"endlocal|eval|exec|exit|export|fg|getopts|goto|hash|let|local|logout|mapfile|path|popd|prompt|"
    r"pushd|read|readarray|readonly|rem|return|set|setlocal|setopt|shift|shopt|source|trap|typeset|"
    r"ulimit|umask|unalias|unset|unsetopt|wait",
    re.I,
)
#: What begins, joins or ends a group, a loop or a condition.
_GROUP = re.compile(
    r"[{}]|\[\[|if|then|else|elif|fi|for|foreach|select|while|until|do|done|case|esac|function|repeat"
)
#: How the command before it ended, its last word or its number, and ``${x:=1}``, which sets x.
_LOOKS_BACK = re.compile(
    r"\$\{?(?:[?!]|_(?!\w)|PIPESTATUS|pipestatus)|\$\{\w+:?=|[%!]errorlevel[%!]", re.I
)
_DRIVE = re.compile(r"[A-Za-z]:")
#: A program whose name only the shell knows: ``$(echo cd) x``.
_UNREAD = re.compile(r"[$`{]")
#: ``cd FOLDER &&`` or ``;`` at the front of a line. The folder stands there as it is, in quotes
#: or without: nothing in it is for the shell to fill in.
_CD = re.compile(
    r"""\s*cd[ \t]+(?:'([^'\n]+)'|"([^"$`\\!\n]+)"|((?:[\w./+,:=@%-]|\\ )+))[ \t]*(?:&&|;)"""
)
#: What could tell whether the ``cd`` before it was there: its last word, where the shell was
#: before it, and another one, for ``cd -`` goes back.
_LOOKS_BACK_AT_CD = re.compile(r"\$\{?_(?!\w)|OLDPWD|~-|\b(?:cd|pushd|popd)\b")
#: A comment, and a line that goes on in the next one.
_NO_SIGN = re.compile(r"#[^\n]*|\\\n|[ \t\r]")


@dataclass(frozen=True)
class LinePart:
    """One part of a line."""

    #: As it stands in the line.
    text: str
    #: It and what follows it behind ``&&`` and ``||``: that hangs on how this part ends.
    onward: str
    #: What it starts, in a pipe and in a ``$( … )`` as well; "" for what can't be told.
    programs: frozenset[str] = field(default_factory=frozenset, compare=False)


def past_start(command: str, start: str) -> str:
    """*command* without the ``cd`` at its front that leads to *start*, the folder in which its
    shell starts: the rest runs there with it and without it. As it is when the folder is another
    one or has a link or ``..`` in its name, and on Windows."""
    found = _CD.match(command)
    if found is None or host_dialects() != ("posix",):
        return command
    quoted, double, bare = found.groups()
    folder = quoted or double or bare.replace("\\ ", " ")
    if folder != ".":
        real = os.path.realpath(start)
        if folder.rstrip("/") != real or os.path.realpath(folder) != real:
            return command
    rest = command[found.end() :].lstrip()
    if not rest or rest[0] in ";&|)" or _LOOKS_BACK_AT_CD.search(rest):
        return command
    return rest


def cut_line(command: str, dialects: tuple[Dialect, ...] | None = None) -> list[list[LinePart]]:
    """The parts of *command*, those that ``&&`` and ``||`` join in one list. Empty when it can't
    be cut safely, or not in the same way for every shell it may run under here."""
    first, *others = [_cut(command, dialect) for dialect in dialects or host_dialects()]
    return first if all(other == first for other in others) else []


def _cut(command: str, dialect: Dialect) -> list[list[LinePart]]:
    scanner = Scanner(command, dialect, 0)
    scanner.run()
    if not scanner.complete or scanner.fed or _LOOKS_BACK.search(command):
        return []
    own = [seg for seg in scanner.segs if not seg.foreign]
    segs: list[Seg] = []
    for seg in sorted(own, key=lambda seg: (seg.start, -seg.end)):
        if not segs or seg.start >= segs[-1].end:  # else it stands in a `$( … )` of that one
            segs.append(seg)
    if not all(_stands_alone(seg, dialect == "posix") for seg in segs):
        return []
    chains: list[list[tuple[int, int]]] = []
    joint, end = ";", 0
    for seg in segs:
        start = seg.words[0][0]
        if chains:
            joint = _joint(command[end:start])
        elif _joint(command[:start]) != ";":
            return []
        end = seg.end
        if joint == ";":
            chains.append([(start, end)])
        elif joint in ("&&", "||"):
            chains[-1].append((start, end))
        elif joint in ("|", "|&"):
            chains[-1][-1] = (chains[-1][-1][0], end)
        else:
            return []
    if _joint(command[end:]) != ";":
        return []
    posix = dialect == "posix"
    starts = [(seg.words[0][0], _program(seg, posix)) for seg in own if seg.words]
    unread = {"" for seg in scanner.segs if seg.foreign}
    return [
        [
            LinePart(
                command[a:b].strip(),
                command[a : chain[-1][1]].strip(),
                frozenset({name for at, name in starts if a <= at < b} | unread),
            )
            for a, b in chain
        ]
        for chain in chains
    ]


def _joint(gap: str) -> str:
    """The sign between two parts; ``;`` for a new line and for nothing."""
    return _NO_SIGN.sub("", gap).strip("\n") or ";"


def _program(seg: Seg, posix: bool) -> str:
    words = [unquote(word, posix) for word in seg.raw_words()]
    at = peel_all(words)
    return program_name(words[at]) if at < len(words) else ""


def _stands_alone(seg: Seg, posix: bool) -> bool:
    words = [unquote(word, posix) for word in seg.raw_words()]
    at = peel_all(words)
    if at >= len(words):  # a variable is set, or a group ends
        return False
    name = program_name(words[at])
    if _CHANGES_THE_SHELL.fullmatch(name) or _DRIVE.fullmatch(name) or _UNREAD.search(name):
        return False
    if name == "printf" and words[at + 1 : at + 2] and words[at + 1].startswith("-v"):
        return False
    return not any(_GROUP.fullmatch(word) for word in words[: at + 1])
