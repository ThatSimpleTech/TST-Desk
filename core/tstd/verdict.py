"""One way to read what a model that checked work answered (TD-5520).

Six places ask a model whether work is right: the after-write review
(``autonomy/verify.py``), a goal's items (``goal_steps.py``), the done-check
(``stop_check.py``), an unattended run's definition of done
(``autonomy/dod.py``), its drift check (``autonomy/supervisor.py``) and the
workflow reviewer (``tools/workflow.py``). Each has its own words, but one
rule holds for all of them:

- a check has three results: passed, failed, or **not checked**;
- no answer, or one that states no verdict, is not checked, never passed;
- a written fail is a fail wherever the reply states it: a reply that says
  both is not a pass.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Generic, TypeVar

V = TypeVar("V")

#: Marks a model may put around a word: quotes, brackets, markdown.
_MARKS = r"[\s\"'\u2018\u2019\u201c\u201d*_`#>~()\[\]{}]*"
_NOT = r"(?P<neg>(?:not|no|never|cannot|can't|does\s+not|doesn't|did\s+not|didn't)\s+(?:a\s+)?)?"
#: An unfilled choice ("pass | fail", "pass or fail") states nothing.
_CHOICE = r"(?!\s*(?:[|/]|or\b))"
#: After a fail word: "Failed to find a problem" says what the checker could
#: not do, so it states no verdict, neither a fail nor a pass.
NOT_FAILED_TO = r"(?!(?<=failed)\s+to\b)"
#: Labels that state a verdict when the reply never says "verdict".
_OTHER_LABELS = (
    "result|status|conclusion|answer|review|overall|outcome|decision|assessment|judgment|judgement"
)


@dataclass(frozen=True)
class Stated(Generic[V]):
    """A verdict a reply states, and where its statement ends."""

    verdict: V
    end: int


def _alternatives(words: Sequence[str]) -> str:
    return "|".join(sorted((re.escape(w) for w in words), key=len, reverse=True))


def read_verdict(
    reply: str, words: Mapping[str, V], *, worst_first: Sequence[V]
) -> Stated[V] | None:
    """The verdict *reply* states, or None when it states none (not checked).

    *words* maps each word (lower case) to its verdict, and *worst_first*
    orders the verdicts: when a reply states several, the worst one is its
    verdict. A word counts as a statement after ``verdict:`` anywhere (also
    as JSON or in markdown). Only without one does a word count after another
    label (``result:``), alone on a line, or at the start of the reply. A
    negated good word ("not a pass") is the worst verdict.
    """
    word = f"(?P<word>{_alternatives(list(words))})"
    worst, best = worst_first[0], worst_first[-1]

    def stated(pattern: str, flags: int = 0) -> list[Stated[V]]:
        found: list[Stated[V]] = []
        for match in re.finditer(pattern, reply, re.IGNORECASE | flags):
            verdict = words[match.group("word").lower()]
            if match.groupdict().get("neg"):
                if verdict != best:
                    continue  # "not a fail" states no verdict
                verdict = worst
            found.append(Stated(verdict, match.end("word")))
        return found

    is_ = r"(?:is\b\s*:?|[:=\-\u2013\u2014])"
    found = stated(rf"\bverdict\b{_MARKS}{is_}{_MARKS}{_NOT}{word}\b{_CHOICE}")
    if not found:
        bad = [w for w, verdict in words.items() if verdict == worst]
        found = [
            *stated(rf"\b(?:{_OTHER_LABELS})\b{_MARKS}{is_}{_MARKS}{_NOT}{word}\b{_CHOICE}"),
            # Alone on its line: "FAIL", "**Passed.**".
            *stated(rf"^[^\w\n]*{_NOT}{word}\b[^\w\n]*$", re.MULTILINE),
            # At the start, as the answer and not as part of a sentence
            # ("Passing this would be a mistake").
            *stated(rf"\A\W*{_NOT}{word}\b{_CHOICE}{_MARKS}(?=[:,.;!\u2013\u2014]|-\s)"),
            # A fail needs no punctuation: "Fail because the tests break".
            *stated(rf"\A\W*(?P<word>{_alternatives(bad)})\b{_CHOICE}{NOT_FAILED_TO}(?![-\w])"),
        ]
    if not found:
        return None
    return min(found, key=lambda s: (worst_first.index(s.verdict), s.end))
