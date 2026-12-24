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

#: Signs a model may put beside a word: "\u274c FAIL", "\u2192 fail".
SIGNS = "\\u2190-\\u21ff\\u2300-\\u23ff\\u2600-\\u27bf\\u2b00-\\u2bff\\ufe0f\\U0001f300-\\U0001faff"
#: Marks a model may put around a word: quotes, brackets, markdown, signs.
_MARKS = rf"[\s\"'\u2018\u2019\u201c\u201d*_`#>~()\[\]{{}}{SIGNS}]*"
#: The same where any mark may start one: a long row of them stays quick to read.
_FEW_MARKS = _MARKS.removesuffix("*") + "{0,20}"
_NOT = (
    r"(?:(?P<neg>not|no|never|cannot|can't|(?:does|did|is)\s+not|(?:does|did|is)n['\u2019]t)\s+)?"
    r"(?:an?\s+)?"
)
_IS = r"(?:is\b\s*:?|(?:would|should)\s+be\b|[:=\-\u2013\u2014])"
#: An unfilled choice ("pass | fail", "pass or fail") states nothing.
_CHOICE = r"(?!\s*(?:[|/]|or\b))"
#: Nor does a word with nothing under it: "Failed: 0", '"fail": false'.
_NONE = r"(?!\W{0,12}(?:0\b(?!\.\d)|(?:none|false)\b[\"'*_`\s]*(?:[.,;})\]]|$|\n)))"
#: After a fail word: "Failed to find a problem" says what the checker could
#: not do, so it states no verdict, neither a fail nor a pass.
NOT_FAILED_TO = r"(?!(?<=failed)\s+to\b)"
#: The word ends its statement.
_ENDS = r"(?=[\"'\u2019\u201d*_`)\]}]*\s*(?:[.,;!}]|\n|$))"
#: A count of what passed that goes on to what failed: "passed 3, failed 2".
_TALLY_WITH_FAILS = re.compile(
    r"\W*\d+\b[^.;\"\n]*?\b(?:fail\w*\W+[1-9]|[1-9]\d*\s+(?:\w+\s+)?fail)", re.IGNORECASE
)
#: What a one-sentence verdict is about.
_WORK = (
    r"(?:it|this|that|(?:this|that|the)\s+"
    r"(?:change|diff|patch|work|code|fix|item|result|review|feature))"
)
#: Where a sentence starts, with its marks.
_SENTENCE = r"(?:^|(?<=[.!?:]\s))[^\w\n]{0,20}"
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
    as JSON or in markdown). Only without one does a good word count after
    another label (``result:``), alone on a line, or at the start of the
    reply; a bad one counts there in any case. A negated good word ("not a
    pass") is the worst verdict.
    """
    worst, best = worst_first[0], worst_first[-1]

    def stated(patterns: Sequence[str]) -> list[Stated[V]]:
        found: list[Stated[V]] = []
        for match in (m for p in patterns for m in re.finditer(p, reply, _FLAGS)):
            groups = match.groupdict()
            verdict = words[groups["word"].lower()] if groups.get("word") else worst
            if groups.get("neg"):
                if verdict != best:
                    continue  # "not a fail" states no verdict
                verdict = worst
            elif verdict == best and _TALLY_WITH_FAILS.match(reply, match.end("word")):
                verdict = worst
            found.append(Stated(verdict, match.end()))
        return found

    any_word = _alternatives(list(words))
    good = _alternatives([w for w, verdict in words.items() if verdict == best])
    bad = _alternatives([w for w, verdict in words.items() if verdict == worst])
    found = stated(_after_verdict(any_word, bad))
    found += stated(
        _fails_beside_a_verdict(good, bad) if found else _without_label(any_word, good, bad)
    )
    if not found:
        return None
    return min(found, key=lambda s: (worst_first.index(s.verdict), s.end))


_FLAGS = re.IGNORECASE | re.MULTILINE


def _after_verdict(any_word: str, bad: str) -> list[str]:
    return [
        rf"\bverdict\b{_MARKS}{_IS}{_MARKS}{_NOT}(?P<word>{any_word})\b{_CHOICE}{_NONE}",
        # A fail needs no colon: "Verdict FAIL". Nor a word: "Verdict: \u274c".
        rf"\bverdict\b{_MARKS}(?P<word>{bad})\b{_CHOICE}{_NONE}{NOT_FAILED_TO}",
        rf"\bverdict\b{_MARKS}{_IS}[\s*_`]*[\u274c\u2717\u2718\U0001f44e]",
    ]


def _fails_beside_a_verdict(good: str, bad: str) -> list[str]:
    """The ways to write a fail that count whatever ``verdict:`` says elsewhere."""
    return [
        rf"\b(?:{_OTHER_LABELS})\b{_MARKS}{_IS}{_MARKS}(?:an?\s+)?(?P<word>{bad})\b{_ENDS}",
        # Alone on its line, or opening it: "**FAIL**", "Fail: the footer".
        rf"^[^\w\n]*(?P<word>{bad})\b{_CHOICE}{_NONE}(?:[^\w\n]*$|[\"'*_`]*:)",
        rf"\b(?:{good})\b[\"'*_`]*\s*[:=]\s*[\"'*_`]*(?:false|no)\b{_ENDS}",
    ]


def _without_label(any_word: str, good: str, bad: str) -> list[str]:
    """The ways a reply that never says ``verdict:`` states one."""
    word = rf"(?P<word>{any_word})\b"
    return [
        *_fails_beside_a_verdict(good, bad),
        rf"\b(?:{_OTHER_LABELS})\b{_MARKS}{_IS}{_MARKS}{_NOT}{word}{_CHOICE}{_NONE}",
        # Alone on its line: "FAIL", "**Passed.**".
        rf"^[^\w\n]*{_NOT}{word}{_NONE}[^\w\n]*$",
        # At the start, as the answer and not as part of a sentence
        # ("Passing this would be a mistake").
        rf"\A\W*{_NOT}{word}{_CHOICE}{_NONE}{_MARKS}(?=[:,.;!\u2013\u2014]|-\s)",
        # A fail needs no punctuation: "Fail because the tests break".
        rf"\A\W*(?P<word>{bad})\b{_CHOICE}{_NONE}{NOT_FAILED_TO}(?![-\w])",
        # After any label: "Footer: FAIL".
        rf"(?:[:=\u2192]|->){_FEW_MARKS}(?P<word>{bad})\b[^\w\n]*$",
        # A sentence that says no more than this: "The change does not pass."
        rf"{_SENTENCE}(?:{_WORK}(?:\s+is|['\u2019]s)?\s+)?(?:an?\s+)?"
        rf"(?P<word>{bad})\b(?:\s+(?:the|this)\s+(?:check|review))?{_ENDS}",
        rf"{_SENTENCE}{_WORK}\s+(?P<neg>(?:does|did|is)(?:\s+not|n['\u2019]t))\s+"
        rf"(?:an?\s+)?(?P<word>{good})\b{_ENDS}",
        rf"\bI(?:['\u2019]d|\s+would|\s+must)\s+(?P<word>{bad})\s+(?:it|this|the)\b",
    ]
