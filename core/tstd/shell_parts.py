"""The commands of a shell line, in order, and what joins them (TD-5520).

What a line's exit code says about the work depends on which command it came
from: ``pytest | tail -5`` ends with ``tail``'s. The scanner behind the
permission rules (:mod:`tstd.policy_shell_scan`) cuts the line; this module
keeps what stands between the pieces. Nothing here allows or refuses a
command.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from .policy_shell import host_dialects
from .policy_shell_scan import Scanner, Seg
from .policy_shell_words import peel_all, unquote

#: What stands before a command: ``;`` is also a new line, ``""`` the start.
Joint = Literal["", ";", "&", "&&", "||", "|"]

_JOINT = re.compile(r"[ \t)]*(&&|\|\||\||&|)")
#: A redirect: a descriptor, the operator, and its target when it is glued on.
_REDIRECT = re.compile(r"^[0-9]*(&>>|&>|>>|>\||>&|>|<<<|<<-|<<|<&|<>|<)(.*)$", re.S)
_NOWHERE = re.compile(r"^(/dev/null|/dev/std(out|err)|nul|&?[0-9-])$", re.I)
_CONDITIONS = frozenset({"if", "elif", "while", "until"})


@dataclass(frozen=True)
class Part:
    """One command of a line."""

    #: Its words as the program gets them, without wrappers, keywords,
    #: assignments and redirects. Empty for a bare ``fi`` or ``X=1``.
    words: tuple[str, ...]
    #: What stands between the command before it and this one.
    joint: Joint
    #: Its output goes to a file.
    writes: bool = False
    #: It decides an ``if`` or a loop.
    condition: bool = False
    #: It was left running: the line went on without it.
    background: bool = False
    #: The text a heredoc feeds it.
    fed: tuple[str, ...] = ()


def parts(command: str) -> list[Part] | None:
    """The commands *command* runs one after the other, or None when it cannot be cut.

    A command inside ``$( … )`` is part of the word it stands in, not of the list.
    """
    segs = _scan(command)
    if segs is None:
        return None
    outer = [s for s in segs if not s.foreign and not any(_holds(o, s) for o in segs)]
    outer.sort(key=lambda s: s.start)
    found: list[Part] = []
    joint: Joint = ""
    for seg, after in zip(outer, [*outer[1:], None], strict=True):
        gap = command[seg.end : after.start if after is not None else len(command)]
        behind = _joint(gap)
        found.append(_part(seg, joint, background=behind == "&"))
        joint = behind
    return found


def every_part(command: str) -> list[Part] | None:
    """Every command *command* can run, those inside ``$( … )`` and ``sh -c`` too."""
    segs = _scan(command)
    return None if segs is None else [_part(seg, "") for seg in segs]


def _scan(command: str) -> list[Seg] | None:
    scanner = Scanner(command, host_dialects()[-1], 0)
    scanner.run()
    return scanner.segs if scanner.complete else None


def _holds(outer: Seg, inner: Seg) -> bool:
    return (
        not outer.foreign
        and outer is not inner
        and outer.start <= inner.start
        and inner.end <= outer.end
    )


def _joint(gap: str) -> Joint:
    found = _JOINT.match(gap)
    sign = found.group(1) if found is not None else ""
    if sign == "&" and host_dialects()[-1] == "cmd":
        return ";"  # cmd's `&` runs the next command when this one has ended
    return sign or ";"  # type: ignore[return-value]


def _part(seg: Seg, joint: Joint, *, background: bool = False) -> Part:
    posix = host_dialects()[-1] == "posix"
    raw = [unquote(word, posix) for word in seg.raw_words()]
    words, writes = _without_redirects(raw)
    # `command -v node` asks where node is; `command node` runs it.
    asks = words[:1] == ["command"] and words[1:2] in (["-v"], ["-V"])
    return Part(
        words=tuple(words if asks else words[peel_all(words) :]),
        joint=joint,
        writes=writes,
        condition=bool(words) and words[0] in _CONDITIONS,
        background=background,
        fed=tuple(seg.bodies),
    )


def _without_redirects(raw: list[str]) -> tuple[list[str], bool]:
    """*raw* without its redirects, and whether one of them writes a file."""
    words: list[str] = []
    writes = False
    k = 0
    while k < len(raw):
        redirect = _REDIRECT.match(raw[k])
        if redirect is None:
            words.append(raw[k])
        else:
            sign, target = redirect.groups()
            if not target:
                k += 1
                target = raw[k] if k < len(raw) else ""
            writes = writes or (">" in sign and not _NOWHERE.match(target))
        k += 1
    return words, writes
