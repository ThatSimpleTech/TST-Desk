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
_LEAVE = (("exit",), ("return",))
#: More commands than this are not read one by one: functions that call each other.
_MOST_COMMANDS = 2000


@dataclass(frozen=True)
class _Function:
    """What a call runs."""

    body: tuple[Part, ...]
    #: It is there whatever happened before: ``cd web && f() { … }`` may not have come to it.
    sure: bool = True
    #: The line writes it down once only.
    once: bool = True

    @property
    def clear(self) -> bool:
        """Whether its end can be told (TD-5608): a ``return`` leaves the function and an
        ``exit`` the line, so one with both can end in ways that a group can't."""
        leaves = {part.words[0] for part in self.body if part.words[:1] in _LEAVE}
        return self.sure and self.once and len(leaves) < len(_LEAVE)


def with_functions(
    found: Sequence[Part], command: str, decide: Callable[[Sequence[Part]], bool]
) -> list[Part]:
    """*found*, the parts of *command*, with the commands of its functions in the place of
    each call whose commands *decide* something for the reader."""
    functions: dict[str, _Function] = {}
    left: list[Part] = []
    #: The line as it stands, for a reader who needs none of the functions.
    marked: list[Part] = []
    k = 0
    while k < len(found):
        cut = _definition(found, k, command)
        if cut is None:
            # One that can't be cut may run, or leave, where nobody sees it.
            unread = bool(_written_down(found[k], command))
            left.append(replace(found[k], unclear=True) if unread else found[k])
            marked.append(left[-1])
            k += 1
            continue
        name, body, stands, after = cut
        marked += [replace(part, in_function=True) for part in found[k:after]]
        k = after
        open_now = sum((s in OPENS) - (s in CLOSES) for part in left for s in signs_of(part))
        sure = not open_now and stands.joint not in ("&&", "||")
        functions[name] = _Function(body, sure, once=name not in functions)
        while left and left[-1].depth > stands.depth:
            left.pop()  # `function f { x=$(npm test); }`: they are the function's
        left.append(stands)
    if not functions:
        return left
    try:
        opened = _called(left, functions, decide, [_MOST_COMMANDS])
    except _TooManyError:
        return [replace(marked[0], unclear=True), *marked[1:]]
    return marked if opened == left else opened


class _TooManyError(Exception):
    """The functions run more commands than are read."""


def _written_down(part: Part, command: str) -> str:
    """The name of the function that *command* writes down at *part*, or ""."""
    if "function" in part.led:
        return (part.led[part.led.index("function") + 1 :] or ("function",))[0]
    name = part.words[0] if len(part.words) == 1 and ")" in part.closes else ""
    return name if name and _definition_of(name).search(command) else ""


def _definition_of(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w-]){re.escape(name)}\s*\(\s*\)")


def _definition(
    found: Sequence[Part], k: int, command: str
) -> tuple[str, tuple[Part, ...], Part, int] | None:
    """The function that is written down at command *k*: its name, its commands, the command
    that stands for it, and the place after it."""
    part, start = found[k], k + 1
    name = _written_down(part, command)
    if not name:
        return None
    while start < len(found) and found[start].depth > part.depth:
        start += 1  # `f() { x=$(npm test); }`: what is in the brackets comes first
    led = part.led
    if "function" in led:
        at = led.index("function")
        led, behind = led[:at], led[at + 2 :]
        if behind[:1] == ("{",):
            start = k
            first = replace(part, led=behind[1:])
        elif part.words or behind:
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
    open_now: list[str] = []
    for n, part in enumerate(found):
        for sign in signs_of(replace(part, closes="")):
            if sign in OPENS:
                open_now.append(sign)
            else:
                del open_now[-1:]
        for k, _ in enumerate(part.closes):
            if open_now[-1:] == ["case"]:
                continue  # the `)` behind a pattern ends nothing
            if not open_now:
                last = replace(part, closes=part.closes[:k])
                return (*found[:n], last), part.closes[k + 1 :]
            open_now.pop()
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
        opened += _in_place(part, inner, function) if decide(inner) else [part]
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


def _in_place(call: Part, inner: Sequence[Part], function: _Function) -> list[Part]:
    """*inner* as a group where the *call* stood. A ``return`` leaves the function, as an
    ``exit`` leaves a subshell; without one, an ``exit`` or a ``cd`` in it is the line's,
    when it is sure that the *function* was there."""
    returns = any(part.words[:1] == ("return",) for part in inner)
    begins, ends = "()" if returns or not function.sure else "{}"
    group = [
        replace(
            part,
            depth=call.depth + part.depth,
            background=part.background or call.background,
            in_function=True,
        )
        for part in inner
    ]
    begun = call.opens + begins
    first = Part((), call.joint, opens=begun, depth=call.depth, unclear=not function.clear)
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
