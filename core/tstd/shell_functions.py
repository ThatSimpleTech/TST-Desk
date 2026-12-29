"""The commands behind a function that a line has of its own (TD-5590).

``run() { echo "+ $*"; "$@"; }; run npm test; run ruff check .`` runs two checks, and
``run npm test`` names no program that is known. So a call is read as the commands of its
function, with the words of the call in them, as the group they are. Only where one of
those checks the work or ends the line: any other function is left as it stands.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from .line_ends import CLOSES, KEYWORDS, OPENS, inner_of, signs_of
from .shell_parts import Part, parts

#: All the words of the call.
_ALL = frozenset({"$@", "$*", "${@}", "${*}"})
_ONE = re.compile(r"\$(?:([1-9])|\{([1-9])\})")
#: More commands than this are not read one by one: functions that call each other.
_MOST_COMMANDS = 2000


@dataclass(frozen=True)
class _Function:
    """What a call runs."""

    body: tuple[Part, ...]
    #: It is there whatever happened before: ``cd web && f() { … }`` may not have come to it.
    sure: bool = True


def with_functions(
    found: Sequence[Part], command: str, decide: Callable[[Sequence[Part]], bool]
) -> list[Part]:
    """*found*, the parts of *command*, with the commands of its functions in the place of
    each call whose commands *decide* something for the reader."""
    functions: dict[str, _Function] = {}
    left: list[Part] = []
    k = 0
    while k < len(found):
        cut = _definition(found, k, command)
        if cut is None:
            left.append(found[k])
            k += 1
            continue
        name, body, stands, k = cut
        open_now = sum((s in OPENS) - (s in CLOSES) for part in left for s in signs_of(part))
        functions[name] = _Function(body, not open_now and stands.joint not in ("&&", "||"))
        while left and left[-1].depth > stands.depth:
            left.pop()  # `function f { x=$(npm test); }`: they are the function's
        left.append(stands)
    if not functions:
        return list(found)
    try:
        opened = _called(left, functions, decide, [_MOST_COMMANDS])
    except _TooManyError:
        return list(found)
    return list(found) if opened == left else opened


class _TooManyError(Exception):
    """The functions run more commands than are read."""


def _definition(
    found: Sequence[Part], k: int, command: str
) -> tuple[str, tuple[Part, ...], Part, int] | None:
    """The function that is written down at command *k*: its name, its commands, the command
    that stands for it, and the place after it."""
    part, start = found[k], k + 1
    while start < len(found) and found[start].depth > part.depth:
        start += 1  # `f() { x=$(npm test); }`: what is in the brackets comes first
    led = part.led
    if "function" in led:
        at = led.index("function")
        name, led, behind = (led[at + 1 : at + 2] or ("",))[0], led[:at], led[at + 2 :]
        if behind[:1] == ("{",):
            start = k
            first = replace(part, led=behind[1:])
        elif part.words or behind:
            return None
    else:
        name = part.words[0] if len(part.words) == 1 and ")" in part.closes else ""
        if not name or not re.search(rf"(?<![\w-]){re.escape(name)}\s*\(\s*\)", command):
            return None
    if start > k:
        first = found[start] if start < len(found) else part
        if not first.opens.startswith("({") or first.led[:1] != ("{",):
            return None
        first = replace(first, opens=first.opens[2:], led=first.led[1:])
    inner = [found[n] for n in inner_of(found, start)]
    cut = _body([*inner, replace(first, joint=";"), *found[start + 1 :]])
    if cut is None:
        return None
    body, closes = cut
    opens = "" if start == k else part.opens
    stands = Part(("true",), part.joint, led=led, opens=opens, closes=closes, depth=part.depth)
    return name, body, stands, start - len(inner) + len(body)


def _body(found: Sequence[Part]) -> tuple[tuple[Part, ...], str] | None:
    """The commands up to the ``}`` that ends the function, and what else ends there."""
    open_now = 0
    for n, part in enumerate(found):
        if part.words[:1] == ("case",):
            return None  # the `)` behind its patterns ends nothing
        for sign in signs_of(replace(part, closes="")):
            open_now += (sign in OPENS) - (sign in CLOSES)
        for k, _ in enumerate(part.closes):
            if not open_now:
                last = replace(part, closes=part.closes[:k])
                return (*found[:n], last), part.closes[k + 1 :]
            open_now -= 1
    return None


def _called(
    found: Sequence[Part],
    functions: Mapping[str, _Function],
    decide: Callable[[Sequence[Part]], bool],
    left: list[int],
) -> list[Part]:
    """*found* with each call that decides something as the commands it runs."""
    opened: list[Part] = []
    for part in found:
        name = part.words[0] if part.words else ""
        function = functions.get(name)
        if function is None:
            opened.append(part)
            continue
        inner = _filled(function.body, part.words[1:])
        left[0] -= len(inner)
        if left[0] < 0:
            raise _TooManyError
        others = {other: known for other, known in functions.items() if other != name}
        inner = _called(inner, others, decide, left)
        opened += _in_place(part, inner, function.sure) if decide(inner) else [part]
    return opened


def _filled(body: Sequence[Part], words: Sequence[str]) -> list[Part]:
    """The commands of a function with the *words* of its call in them."""
    filled: list[Part] = []
    for part in body:
        if part.words[:1] == ("shift",):
            number = part.words[1] if len(part.words) > 1 else "1"
            words = words[int(number) if number.isdecimal() else len(words) :]
        filled.append(_with_words(part, words))
    return filled


def _with_words(part: Part, words: Sequence[str]) -> Part:
    def one(found: re.Match[str]) -> str:
        at = int(found[1] or found[2])
        return words[at - 1] if at <= len(words) else ""

    if part.words[:1] and part.words[0] in _ALL:  # `"$@"` runs them, with what starts them
        cut = parts(shlex.join([*words, *part.words[1:]])) if words else []
        if not cut or len(cut) > 1:
            return replace(part, words=(*words, *part.words[1:]))
        return replace(part, words=cut[0].words, led=part.led + cut[0].led)
    own = (" ".join(words) if word in _ALL else _ONE.sub(one, word) for word in part.words)
    return replace(part, words=tuple(own))


def _in_place(call: Part, inner: Sequence[Part], sure: bool) -> list[Part]:
    """*inner* as a group where the *call* stood. A ``return`` leaves the function, as an
    ``exit`` leaves a subshell; without one, an ``exit`` or a ``cd`` in it is the line's,
    when it is *sure* that the function was there."""
    returns = any(part.words[:1] == ("return",) for part in inner)
    begins, ends = "()" if returns or not sure else "{}"
    group = [
        replace(
            part,
            depth=call.depth + part.depth,
            background=part.background or call.background,
        )
        for part in inner
    ]
    first = Part((), call.joint, opens=call.opens + begins, depth=call.depth)
    keywords = tuple(word for word in call.led if word in KEYWORDS or word in ("{", "!"))
    before: list[Part] = []
    if keywords:  # they stand in front of the group
        before = [replace(first, led=keywords, opens=call.opens, condition=call.condition)]
        first = replace(first, joint=";", opens=begins)
    last = group[-1]
    group[-1] = replace(
        last,
        group_targets=last.group_targets + call.targets + call.group_targets,
        closes=last.closes + ends + call.closes,
    )
    return [*before, first, *group]
