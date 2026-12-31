"""Where the text an ``fs_edit`` could not find probably is (TD-5497).

A target that isn't in the file is nearly always a small slip: other
indentation, a line number copied from ``fs_read``, a word that has changed
since. Naming the closest text with its line lets the model fix that one edit
without reading the file again.
"""

from __future__ import annotations

import heapq
import re
from collections import defaultdict
from collections.abc import Callable
from difflib import SequenceMatcher
from itertools import pairwise

from ..clip_text import keep_start

NOTHING_CLOSE = "Nothing in the file is close to it."

#: Lines of the file one hint shows, and characters of each.
_SHOWN_LINES = 20
_SHOWN_CHARS = 400
#: Characters of a target and of a place that are compared for likeness: the
#: comparison is quadratic, and the start is enough to tell places apart.
_COMPARED_CHARS = 1000
#: Places compared in full, and the share of the target one must contain.
_PLACES = 15
_ALIKE = 0.5

#: ``12: `` from fs_read; ``path:12: `` or ``path-12- `` from fs_grep.
_PASTED = re.compile(r"[ \t]*(?:[^\s:]+?(?P<sep>[:-]))?\d+(?(sep)(?P=sep)|:)(?: |$)")


def _stripped(line: str) -> str:
    return line.strip()


def _squeezed(line: str) -> str:
    return "".join(line.split())


def lines_text(numbers: list[int]) -> str:
    """``line 3`` or ``lines 3, 9, 20``; a long list is cut and says so."""
    shown = ", ".join(str(n) for n in numbers[:10])
    more = f" and {len(numbers) - 10} more" if len(numbers) > 10 else ""
    return f"line{'' if len(numbers) == 1 else 's'} {shown}{more}"


class TextIndex:
    """One file's text, ready to be asked about several missing targets.

    Lines are numbered as ``fs_read`` numbers them. Blank lines take no part
    in matching, so ``_solid`` holds the numbers of the others.
    """

    def __init__(self, text: str) -> None:
        self._text = text
        self._lines = text.splitlines()
        self._solid = [i for i, line in enumerate(self._lines) if line.strip()]
        self._places: dict[str, list[int]] = defaultdict(list)
        for at, i in enumerate(self._solid):
            self._places[self._lines[i].strip()].append(at)

    def lines_with(self, target: str) -> list[int]:
        """The line each occurrence of *target* starts on."""
        found: list[int] = []
        at, line = 0, 1
        while target and (hit := self._text.find(target, at)) != -1:
            line += len((self._text[at:hit] + "|").splitlines()) - 1
            found.append(line)
            at = hit + len(target)
            line += len((target + "|").splitlines()) - 1
        return found

    def explain(self, target: str) -> str:
        """Why *target* isn't there: what differs, or else the closest text."""
        if there := self.lines_with(target):
            return f"It is there now, on {lines_text(there)}: a later edit in this call put it in."
        if not target.strip():
            return NOTHING_CLOSE
        if there := self.lines_with(target.strip("\n")):
            return f"Only the line breaks at its start or end differ from {lines_text(there)}."
        return (
            self._only_spacing(target)
            or self._pasted_numbers(target)
            or self._closest(target)
            or NOTHING_CLOSE
        )

    def _only_spacing(self, target: str, *, whole_start: bool = False) -> str | None:
        wanted = target.splitlines()
        solid = [i for i, line in enumerate(wanted) if line.strip()]
        gaps = [b - a for a, b in pairwise(solid)]
        for clean, what in ((_stripped, "indentation or trailing space"), (_squeezed, "spacing")):
            places = self._fits([clean(wanted[i]) for i in solid], clean, whole_start)
            if not places:
                continue
            here = self._solid[places[0] : places[0] + len(solid)]
            differs = f"the {what} differs"
            if gaps != [b - a for a, b in pairwise(here)]:
                differs = "the spacing or blank lines differ"
            others = [self._solid[p] + 1 for p in places[1:]]
            also = f" (also at {lines_text(others)})" if others else ""
            if any(self._lines[i].startswith("\t") for i in here) and "\t" not in target:
                also += " (the file indents with tabs)"
            return (
                f"Only {differs} from {self._span(here)}{also}:\n{self._shown(here[0], here[-1])}"
            )
        return None

    def _fits(self, wanted: list[str], clean: Callable[[str], str], whole_start: bool) -> list[int]:
        """Places where *wanted* fits, comparing lines as *clean* leaves them.

        A target may start and end inside a line, so its first line has to
        match only the end of one (all of it with *whole_start*), and its
        last only the start.
        """
        have = [clean(self._lines[i]) for i in self._solid]
        first, middle, last, n = wanted[0], wanted[1:-1], wanted[-1], len(wanted)
        if n == 1:
            return [
                at
                for at, line in enumerate(have)
                if (line.startswith(first) if whole_start else first in line)
            ]
        return [
            at
            for at in range(len(have) - n + 1)
            if have[at + n - 1].startswith(last)
            and (have[at] == first if whole_start else have[at].endswith(first))
            and have[at + 1 : at + n - 1] == middle
        ]

    def _pasted_numbers(self, target: str) -> str | None:
        lines = target.splitlines()
        cut = [_PASTED.match(line) for line in lines]
        if not all(m or not line.strip() for m, line in zip(cut, lines, strict=True)):
            return None
        bare = "\n".join(line[m.end() :] if m else "" for m, line in zip(cut, lines, strict=True))
        # The number stood before the start of a line, so the rest must be
        # one from its start; otherwise "1: red" would look like a paste of
        # the end of "2: red".
        if not bare.strip() or (says := self._only_spacing(bare, whole_start=True)) is None:
            return None
        start = "It has line numbers pasted in from a read or a search; the file has none. "
        if there := self.lines_with(bare):
            last = there[0] + len(bare.splitlines()) - 1
            return f"{start}Without them it matches {self._span([there[0] - 1, last - 1])}."
        return f"{start}Without them: {says[0].lower()}{says[1:]}"

    def _closest(self, target: str) -> str | None:
        wanted = [line.strip() for line in target.splitlines() if line.strip()]
        size = len(wanted)
        goal = "\n".join(wanted)[:_COMPARED_CHARS]
        # The target stays the second sequence: SequenceMatcher keeps its
        # work on that one between comparisons.
        matcher = SequenceMatcher(None, "", goal, autojunk=False)
        best, share = None, 0.0
        for at in sorted(self._candidates(wanted)):
            here = self._solid[at : at + size]
            matcher.set_seq1("\n".join(self._lines[i].strip() for i in here)[:_COMPARED_CHARS])
            # Runs of one or two characters turn up in any two texts.
            same = sum(b.size for b in matcher.get_matching_blocks() if b.size > 2)
            if same / len(goal) > share:
                best, share = here, same / len(goal)
        if best is None or share < _ALIKE:
            return None
        differs = next(
            (i for i, want in zip(best, wanted, strict=False) if self._lines[i].strip() != want),
            best[0],
        )
        start = best[0]
        part = ""
        if best[-1] - best[0] >= _SHOWN_LINES and differs - 3 > start:
            start = differs - 3
            part = f"; from line {start + 1}"
        return f"The closest text is {self._span(best)}{part}:\n{self._shown(start, best[-1])}"

    def _candidates(self, wanted: list[str]) -> set[int]:
        """Where *wanted* might start, going by its lines and by its longest one."""
        votes: dict[int, float] = defaultdict(float)
        for k, line in enumerate(wanted):
            places = self._places.get(line, [])
            for at in places:
                # A line that is everywhere ("}") says little about where.
                votes[max(at - k, 0)] += 1 / len(places)
        out = set(heapq.nlargest(_PLACES, votes, key=votes.__getitem__))
        k, longest = max(enumerate(wanted), key=lambda pair: len(pair[1]))
        longest = longest[:_COMPARED_CHARS]
        grams = {longest[i : i + 3] for i in range(max(len(longest) - 2, 1))}
        alike = {line: sum(gram in line for gram in grams) for line in self._places}
        for line in heapq.nlargest(_PLACES, alike, key=alike.__getitem__):
            out.update(max(at - k, 0) for at in self._places[line][:_PLACES])
        return out

    def _span(self, here: list[int]) -> str:
        first, last = here[0] + 1, here[-1] + 1
        return f"line {first}" if first == last else f"lines {first}-{last}"

    def _shown(self, first: int, last: int) -> str:
        """The file's own text, so it can be copied as it is."""
        lines = self._lines[first : min(last + 1, first + _SHOWN_LINES)]
        return "\n".join(
            line
            if len(line) <= _SHOWN_CHARS
            else f"{keep_start(line, _SHOWN_CHARS, '')}… (line cut here)"
            for line in lines
        )
