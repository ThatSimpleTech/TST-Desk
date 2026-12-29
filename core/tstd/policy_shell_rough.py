"""The commands of a line that can't be cut with confidence, for what is fed to them (TD-5608).

In ``[[ -f a ]] && echo 'git push' | bash`` nothing is certain for :mod:`tstd.policy_shell_scan`
after ``[[``, because the shells disagree. No ``auto`` rule applies then, so reading too much
costs nothing but a question: the line is cut at every sign outside of quotes, twice, once
with each ``$( … )`` and ``<( … )`` as commands and once as a word.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterator

from .policy_shell_scan import QUOTED, Scanner, Seg

_SIGNS = "|&;()\n"
_INNER = rf"""[$<]\((?:{QUOTED}|[^()"'\\])*\)"""
_CUTS = tuple(
    (
        re.compile(rf"""(?:{one}|[^;&|\n()`"'\\])+""", re.S),
        re.compile(rf"""(?:{one}|[^\s"'\\])+""", re.S),
    )
    for one in (QUOTED, f"{_INNER}|{QUOTED}")
)
#: A heredoc whose end is named by a plain word.
_HEREDOC = re.compile(r"""(?<!<)<<-?[ \t]*(['"]?)(\w+)\1""")


def lines_of(scanner: Scanner) -> Iterator[list[Seg | str]]:
    """The commands and the signs of each line of *scanner*, as they stand in its ``lines``."""
    yield from scanner.lines
    for text in scanner.odd:
        left, bodies = _without_bodies(text)
        for piece, word in _CUTS:
            yield _line(left, bodies, piece, word)


def _without_bodies(text: str) -> tuple[str, list[tuple[int, str]]]:
    """*text* without its heredocs, and the place of each one's ``<<`` with its body."""
    left, at = "", 0
    bodies: list[tuple[int, str]] = []
    while (doc := _HEREDOC.search(text, at)) is not None:
        start = text.find("\n", doc.end()) + 1
        if not start:
            break
        end = re.compile(rf"^\t*{doc[2]}$", re.M).search(text, start)
        stop = len(text) if end is None else end.end()
        bodies.append((len(left) + doc.start() - at, text[start:stop]))
        left += text[at:start]
        at = stop
    return left + text[at:], bodies


def _line(
    text: str, bodies: list[tuple[int, str]], piece: re.Pattern[str], word: re.Pattern[str]
) -> list[Seg | str]:
    line: list[Seg | str] = []
    at, left = 0, deque(bodies)
    for found in piece.finditer(text):
        line += [sign for sign in text[at : found.start()] if sign in _SIGNS]
        at = found.end()
        own = []
        while left and left[0][0] < at:
            own.append(left.popleft()[1])
        words = [one.span() for one in word.finditer(text, *found.span())]
        if words:
            line.append(Seg(text, found.start(), at, words, own))
    return line + [sign for sign in text[at:] if sign in _SIGNS]
