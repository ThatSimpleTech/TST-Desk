"""One pattern for many lines at once, where ``fs_grep`` tried each line (TD-5577).

Handing every line of a project to the engine by itself costs about 3 µs a
line, and hardly any line holds a hit. Searching a whole block of lines in
one call is far cheaper, but as written a pattern means something else
there: ``^`` is the start of the block, ``\\s+`` runs on into the next line,
``foo(?!\\s)`` sees the line break that a line by itself doesn't have.

So the pattern is rewritten until nothing in it can match a line break. A
line's edge in the block is then the same as the edge of a text to every
part of it, and it matches in the block exactly where it matches in a line.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..late import regex

#: The parts of a pattern whose meaning inside a block is certain. A pattern
#: with any other part (``(?x)``, ``\\G``, ``\\p{…}``, fuzzy ``{e<=1}``, nested
#: sets, …) is matched line by line, so leaving one out here costs time only.
#: ``(?i:…)`` is left out because the engine then misreads sets with a range.
_PART = re.compile(
    r"""
    (?P<letters> [^\\\[({\n.^$|)*+?]+ )
  | (?P<repeat> [*+?] | \{ [0-9]*,?[0-9]* \} )
  | (?P<or> \| )
  | (?P<group> \( (?: (?![?*]) | \?: | \?> | \?P?<[^\W\d]\w*> ) )
  | (?P<look> \(\? <?[=!] )
  | (?P<close> \) )
  | (?P<edge> \\[AZ] )
  | (?P<char>
        \n
      | \\ (?: [\W_] | [dDsSwWnrt] | x[0-9a-fA-F]{2} | u[0-9a-fA-F]{4} )
      | \[ \^?\]? (?: [^\\\[\]] | \\[\W_dDsSwWnrtfvabxu0-9] )* \]
    )
  | (?P<other>
        [.^$]
      | \\ (?: [bB] | [1-9](?![0-9]) )
      | \(\?P= [^\W\d]\w* \)
      | \{ (?![0-9deis,])
    )
    """,
    re.VERBOSE,
)

_FLAGS = re.compile(r"\(\?[ims]+\)")


@dataclass(frozen=True)
class BlockPattern:
    """A pattern for a text of lines joined by ``\\n``."""

    #: A match it finds starts in a line that the pattern matches by itself,
    #: and it finds one in every such line.
    compiled: regex.Pattern[str]
    #: Every such line has one of these in it; empty if there is no telling.
    words: tuple[str, ...]

    def may_match(self, text: str) -> bool:
        """Whether *text* is worth a search.

        Looking for a few words is many times faster than the engine is with
        ``cherry|pine|bridge``, which it tries at every letter.
        """
        return not self.words or any(word in text for word in self.words)


def across_lines(pattern: str, flags: int) -> BlockPattern | None:
    """*pattern*, which is known to compile, for a block of lines; None if that isn't certain."""
    parts: list[re.Match[str]] = []
    at = 0
    any_case = bool(flags & regex.IGNORECASE)
    if leading := _FLAGS.match(pattern):
        # Not "s", so that "." stops at the break; "m" is on for all.
        any_case = any_case or "i" in leading[0]
        at = leading.end()
    while at < len(pattern):
        part = _PART.match(pattern, at)
        if part is None:
            return None
        parts.append(part)
        at = part.end()
    if _lone_sets(parts) > 1:
        return None
    flags = regex.MULTILINE | (regex.IGNORECASE if any_case else 0)
    try:
        compiled = regex.compile("".join(map(_in_a_line, parts)), flags)
    except Exception:  # whatever the engine has against it, line by line works
        return None
    return BlockPattern(compiled, () if any_case else _words_needed(parts))


def _lone_sets(parts: list[re.Match[str]]) -> int:
    """How many branches are one negated set and nothing else.

    The engine takes ``[^a]|[^b]`` for ``[^ab]``, which is wrong, but not once
    each has the line break in it. The answer is to be the same either way.
    """
    kinds = ["or", *(part.lastgroup for part in parts), "or"]
    return sum(
        part[0].startswith("[^") and before in ("or", "group", "look") and after in ("or", "close")
        for before, part, after in zip(kinds, parts, kinds[2:], strict=False)
    )


def _in_a_line(part: re.Match[str]) -> str:
    """The *part*, unable to match a line break."""
    text = part[0]
    if part["edge"]:
        return "^" if text == r"\A" else "$"
    # The engine knows best what a set or an escape matches: for one, it takes
    # [^\s\S] for any character, and does so with \n added to it too.
    if not part["char"] or not regex.match(text, "\n"):
        return text
    shorter = ""
    if text in (r"\s", r"\D", r"\W"):
        shorter = f"[^\\{text[1].swapcase()}\\n]"
    elif text.startswith("[^") and not text.endswith("-]"):
        shorter = text[:-1] + r"\n]"
    if shorter and not regex.match(shorter, "\n"):
        return shorter
    return rf"(?:(?!\n){text})"


@dataclass
class _Branches:
    """What the branches (``a|b``) of a pattern, or of a group in it, need."""

    counts: bool = True  # not a lookaround, whose text need not be there
    words: list[str] = field(default_factory=list)  # one or more for every finished branch
    sure: bool = True  # no finished branch is without
    best: tuple[str, ...] = ()  # the open branch can't match without one of these
    run: str = ""  # letters read one after the other, up to here

    def take(self, words: tuple[str, ...]) -> None:
        """Keep *words* if they are longer than the best so far, or as long and fewer."""
        if words and (min(map(len, words)), -len(words)) > (
            min(map(len, self.best), default=0),
            -len(self.best),
        ):
            self.best = words

    def end_run(self) -> None:
        self.take((self.run,) if self.run else ())
        self.run = ""

    def end_branch(self) -> None:
        self.end_run()
        self.sure = self.sure and bool(self.best)
        self.words += self.best
        self.best = ()

    def needed(self) -> tuple[str, ...]:
        self.end_branch()
        return tuple(self.words) if self.sure and self.counts else ()


def _words_needed(parts: list[re.Match[str]]) -> tuple[str, ...]:
    """Words of which a line has at least one if it matches; none if there is no telling."""
    whole = _Branches()
    around: list[_Branches] = []  # the groups the open one stands in
    here = whole
    for i, part in enumerate(parts):
        text, kind = part[0], part.lastgroup
        if kind == "letters":
            here.run += text
        elif kind == "char" and len(text) == 2 and text[0] == "\\" and not text[1].isalnum():
            here.run += text[1]
        elif kind == "repeat":
            here.run = here.run[:-1]  # it may be there no times
            here.end_run()
        elif kind == "or":
            here.end_branch()
        elif kind in ("group", "look"):
            here.end_run()
            around.append(here)
            here = _Branches(counts=kind == "group")
        elif kind == "close":
            needed = here.needed()
            here = around.pop()
            if i + 1 == len(parts) or parts[i + 1].lastgroup != "repeat":
                here.take(needed)
        else:
            here.end_run()
    return whole.needed()
