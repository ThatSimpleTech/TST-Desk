"""One way to read what a model that checked work answered (TD-5520).

Six places ask a model whether work is right: the after-write review
(``autonomy/verify.py``), a goal's items (``goal_steps.py``), the done-check
(``stop_check.py``), an unattended run's definition of done
(``autonomy/dod.py``), its drift check (``autonomy/supervisor.py``) and the
workflow reviewer (``tools/workflow.py``). Each has its own words, but one
rule holds for all of them:

- a check has three results: passed, failed, or **not checked**;
- no answer, or one that states no verdict, is not checked, never passed;
- the answer in the form that was asked for decides. What the reply says about
  the work beside it ("it sets status: failed") does not, but a reply that
  gives that same kind of answer twice, once as a fail, is not a pass.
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
#: An unfilled choice ("pass | fail", "pass or fail") states nothing. It is on
#: one line: a table may start on the next.
_CHOICE = r"(?![ \t]*(?:[|/]|or\b))"
#: A fail word with nothing under it states none: "Failed: 0", '"fail": false'.
_NOTHING_UNDER = re.compile(
    r"[\"'*_`]*\s*[:=]\W{0,12}(?:0\b(?!\.\d)|(?:none|false)\b[\"'*_`\s]*(?:[.,;})\]]|$|\n))",
    re.IGNORECASE | re.MULTILINE,
)
#: After a fail word: "Failed to find a problem" says what the checker could
#: not do, so it states no verdict, neither a fail nor a pass.
NOT_FAILED_TO = r"(?!(?<=failed)\s+to\b)"
#: The word ends its statement.
_ENDS = r"(?=[\"'\u2019\u201d*_`)\]}]*\s*(?:[.,;!}]|\n|$))"
#: A count of what passed that goes on to what failed: "passed 3, failed 2".
_TALLY_WITH_FAILS = re.compile(
    r"[ \t:=]*\d+\b[^.;\"\n]*?\b(?:fail\w*\W+[1-9]|[1-9]\d*\s+(?:\w+\s+)?fail)", re.IGNORECASE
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


_SOME = r"(?:[1-9]\d*|one|two|three|four|five|some|several|many|most|a\s+few|both|all)"
_KIND = r"(?:unit|integration|e2e|ui|api|new|old|existing|other)"
#: "2 of 9 tests", "the cart tests", "test_cart.py", "the suite". Not "the page lists tests".
_TESTS = (
    r"(?:"
    rf"(?:(?:the|these|those|its|an?|{_SOME})\s+)+(?:of\s+(?:the\s+|its\s+)?)?"
    r"(?:(?!(?:no|not|shows|lists|prints|counts|names|says|marks|runs|adds|fixes|covers|makes)\s)"
    r"[\w./-]+\s+){0,2}?(?:tests?(?:\s+(?:cases?|suite))?|suite|specs?|assertions?)"
    rf"|(?:{_KIND}\s+)?tests|\S{{0,80}}\btest_\S{{1,120}}|\S{{1,80}}[._](?:test|spec)\.\w+"
    r")(?:\s+(?:in|for)\s+(?:the\s+)?[\w./-]+)?"
)
_RUN = (
    r"(?:pytest|jest|vitest|mocha|(?:npm|yarn|pnpm|go|cargo)(?:\s+run)?\s+test|"
    r"the\s+(?:test\s+)?(?:suite|run))"
)
#: What may follow "fail". Not "fail to run", "fail when", "failed before", "failing logins".
_THEN = (
    r"(?=\W*$|\s*(?:[,(]|:(?!\W*(?:0|none)\b))|\s+(?:in|on|for|with|under|at(?!\s+first)|again|here|now|locally|because|"
    r"due|and|not|too|there)\b)"
)
_LEFT = r"(?=\W*$|\s*[,:(]|\s+(?:remain\w*|left)\b)"
#: What says that tests fail, where a statement begins (TD-5549, TD-5605).
_TESTS_FAIL = re.compile(
    rf"{_TESTS}\s+(?:(?:still|now|also|all|are|is|do|have|has)\s+){{0,3}}"
    rf"(?:(?:fail(?:s|ed|ing)?|red|broken)\b{_THEN}"
    r"|(?:do|does|did|are|is)(?:\s+not|n['\u2019]t)\s+(?:(?:all|yet|even)\s+)?pass(?:ing)?\b"
    rf"{_THEN})"
    r"|not\s+all\s+(?:the\s+|of\s+the\s+)?(?:\w+\s+)?tests\s+pass"
    rf"|(?:with|there\s+(?:is|are)(?:\s+still)?)\s+(?:an?|{_SOME})\s+(?:still\s+)?"
    rf"(?:fail(?:ing|ed)\s+(?:\w+\s+)?tests?\b|test\s+failures?\b)(?:{_THEN}|{_LEFT})"
    rf"|{_SOME}\s+(?:still\s+)?(?:fail(?:ing|ed)\s+(?:\w+\s+)?tests?|test\s+failures?)\b{_LEFT}"
    rf"|(?:(?:{_KIND}|the|all)\s+)?tests?(?:\s+files?)?[\"'*_`]*\s*[:=]{_FEW_MARKS}"
    rf"(?:[1-9]\d*\s+)?fail(?:s|ed|ing|ures?)?\b(?!\W{{0,5}}0\b){_THEN}(?!\s+(?:and|for)\b)"
    r"|(?:(?:\d+\s+)?tests?(?:\s+files?)?\W+|results?\W+)?"
    r"(?:\d+\s+passed\b\W{1,3}(?:and\s+)?[1-9]\d*\s+failed|"
    r"[1-9]\d*\s+failed\b\W{1,3}(?:and\s+)?\d+\s+passed)\b"
    rf"|{_RUN}\s*\b(?:still\s+|now\s+)?(?:(?:reports?|reported|shows?|showed|gives?|gave|has|had|"
    r"ends?\s+with|ended\s+with|:)\s+[1-9]\d*\s+(?:\w+\s+)?fail(?:ures?|ed|ing)\b"
    rf"|exit(?:s|ed)\s+with\s+(?:(?:code|status)\s+)?[1-9]|fail(?:s|ed)\b{_THEN})"
    rf"|(?:(?:the\s+)?tests?\s+(?:were|was)\s+run|(?:i|we)\s+ran\s+(?:the|all|its)\s+(?:\w+\s+)?"
    rf"tests?)\W+(?:(?:and|but)\s+)?{_SOME}\s+(?:of\s+them\s+)?(?:still\s+)?fail(?:s|ed)?\b{_THEN}"
    r"|(?-i:FAILED)\s+\S{0,120}\btest",
    re.IGNORECASE,
)
#: Where one may begin: with the sentence or a part of it, behind the verdict.
_BEGINS = re.compile(
    r"(?:^|[(,:\u2013\u2014]|\s-|\b(?:and|but|though|although|however|yet|that)\b)"
    rf"{_MARKS}(?:[-+=]+\s+)?(?:(?:pass(?:es|ed)?|still|currently|now|also)\b\W*)*",
    re.IGNORECASE,
)
#: The words before it make it a case, or another time.
_ONLY_IF = re.compile(
    r"\b(?:if(?!\s+(?:you|we|i)\s+run)|when|whenever|without|before|until|earlier|previously|first|"
    r"would|could|should|used\s+to|expected)\b",
    re.IGNORECASE,
)
#: And those behind it: the old code, or the same tests pass here.
_ELSEWHERE = re.compile(
    r"\bon\s+(?:the\s+)?(?:main|master|base|old|original|previous|first|parent|unchanged)\b(?!\.)"
    r"|\b(?:old|original|previous)\s+(?:code|version)\b|\bas\s+(?:expected|asked|requested)\b"
    r"|\b(?:on\s+purpose|by\s+design|before|earlier|without|until)\b"
    r"|\b(?:and|but|both|all|they)\s+(?:(?:now|then|all|they)\s+)*pass",
    re.IGNORECASE,
)
_ALL_PASS_NOW = re.compile(
    r"\b(?:all|both|they)\b(?:\s+(?!others?\b|rest\b)[\w-]+){0,4}?\s+pass(?:es|ed)?\s+(?:now|again)\b"
    r"|\bnow\s+(?:they\s+)?(?:all|both)\b(?:\s+(?!others?\b|rest\b)[\w-]+){0,3}?\s+pass",
    re.IGNORECASE,
)


def names_failing_tests(reply: str) -> bool:
    """Whether *reply* says that tests fail now: "Verdict: pass, but 2 tests fail" (TD-5549).

    A sentence of another matter that only speaks of failing tests does not: "It fixes the
    two failing tests" (TD-5605).
    """
    fails = False
    for sentence in re.split(r"\n|(?<=[.;!?])\s", reply):
        fails = (fails and not _ALL_PASS_NOW.search(sentence)) or _fail_now(sentence)
    return fails


def _fail_now(sentence: str) -> bool:
    for begins in _BEGINS.finditer(sentence):
        said = _TESTS_FAIL.match(sentence, begins.end())
        if (
            said is not None
            and not _ONLY_IF.search(sentence, 0, begins.end())
            and not _ELSEWHERE.search(sentence, said.end())
        ):
            return True
    return False


@dataclass(frozen=True)
class Stated(Generic[V]):
    """A verdict a reply states, and where its statement ends."""

    verdict: V
    end: int


def _alternatives(words: Sequence[str]) -> str:
    return "|".join(sorted((re.escape(w) for w in words), key=len, reverse=True))


def read_verdict(
    reply: str,
    words: Mapping[str, V],
    *,
    worst_first: Sequence[V],
    one_word: bool = False,
) -> Stated[V] | None:
    """The verdict *reply* states, or None when it states none (not checked).

    *words* maps each word (lower case) to its verdict, and *worst_first*
    orders the verdicts. A reply is read for one kind of answer after the
    other: a word after ``verdict:`` (also as JSON or in markdown), then a word
    that is the answer (alone on its line, opening the reply, after
    ``result:``), then a sentence that says the work fails. The first kind it
    has decides, by the worst verdict given that way. A negated good word
    ("not a pass") is the worst verdict.

    *one_word* is for a checker that was asked for the word alone: a line that
    says no more than the word is then of the first kind too, unless it is in a
    list or a quote.
    """
    worst, best = worst_first[0], worst_first[-1]

    def stated(patterns: Sequence[str], text: str = reply) -> list[Stated[V]]:
        found: list[Stated[V]] = []
        for match in (m for p in patterns for m in re.finditer(p, text, _FLAGS)):
            groups = match.groupdict()
            verdict = words[groups["word"].lower()] if groups.get("word") else worst
            if groups.get("neg"):
                if verdict != best:
                    continue  # "not a fail" states no verdict
                verdict = worst
            elif verdict == best and _TALLY_WITH_FAILS.match(reply, match.end("word")):
                verdict = worst
            elif verdict == worst and "word" in groups:
                if _NOTHING_UNDER.match(reply, match.end("word")):
                    continue
            found.append(Stated(verdict, match.end()))
        return found

    any_word = _alternatives(list(words))
    good = _alternatives([w for w, verdict in words.items() if verdict == best])
    bad = _alternatives([w for w, verdict in words.items() if verdict == worst])
    for kind in (_after_verdict, _as_the_answer, _in_a_sentence):
        found = stated(kind(any_word, good, bad))
        if one_word and kind is _after_verdict:
            found += stated([_alone(any_word)], _CODE_BLOCK.sub(_blank, reply))
        if found:
            return min(found, key=lambda s: (worst_first.index(s.verdict), s.end))
    return None


_FLAGS = re.IGNORECASE | re.MULTILINE
_CODE_BLOCK = re.compile(r"^[ \t]*(```|~~~).*?^[ \t]*\1", re.MULTILINE | re.DOTALL)


def _blank(match: re.Match[str]) -> str:
    """As long as the match, so that what follows keeps its place."""
    return re.sub(r"[^\n]", " ", match[0])


def _alone(any_word: str) -> str:
    """The word alone on its line, not as a list item or in a quote."""
    return rf"^(?![ \t]*(?:[-+*\u2022][ \t]|>))[^\w\n]*{_NOT}(?P<word>{any_word})\b[^\w\n:]*$"


def _after_verdict(any_word: str, good: str, bad: str) -> list[str]:
    return [
        rf"\bverdict\b{_MARKS}{_IS}{_MARKS}{_NOT}(?P<word>{any_word})\b{_CHOICE}",
        # A fail needs no colon: "Verdict FAIL". Nor a word: "Verdict: \u274c".
        rf"\bverdict\b{_MARKS}(?P<word>{bad})\b{_CHOICE}{NOT_FAILED_TO}",
        rf"\bverdict\b{_MARKS}{_IS}[\s*_`]*[\u274c\u2717\u2718\U0001f44e]",
    ]


def _as_the_answer(any_word: str, good: str, bad: str) -> list[str]:
    word = rf"(?P<word>{any_word})\b"
    return [
        rf"\b(?:{_OTHER_LABELS})\b{_MARKS}{_IS}{_MARKS}{_NOT}{word}{_CHOICE}",
        # Alone on its line: "FAIL", "**Passed.**".
        rf"^[^\w\n]*{_NOT}{word}[^\w\n:]*$",
        # At the start, as the answer and not as part of a sentence
        # ("Passing this would be a mistake").
        rf"\A\W*{_NOT}{word}{_CHOICE}(?={_MARKS}(?:[:,.;!\u2013\u2014]|-\s)|\s*\()",
        # A fail needs no punctuation: "Fail because the tests break".
        rf"\A\W*(?P<word>{bad})\b{_CHOICE}{NOT_FAILED_TO}(?![-\w])",
        # It may open any line: "Fail: the footer".
        rf"^[^\w\n]*(?P<word>{bad})\b[\"'*_`]*:",
        rf"\b(?:{good})\b[\"'*_`]*\s*[:=]\s*[\"'*_`]*(?:false|no)\b{_ENDS}",
    ]


def _in_a_sentence(any_word: str, good: str, bad: str) -> list[str]:
    return [
        # After any label: "Footer: FAIL".
        rf"(?:[:=\u2192]|->){_FEW_MARKS}(?P<word>{bad})\b[^\w\n]*$",
        # A sentence that says no more than this: "The change does not pass."
        rf"{_SENTENCE}(?:{_WORK}(?:\s+is|['\u2019]s)?\s+)?(?:an?\s+)?"
        rf"(?P<word>{bad})\b(?:\s+(?:the|this)\s+(?:check|review))?{_ENDS}",
        rf"{_SENTENCE}{_WORK}\s+(?P<neg>(?:does|did|is)(?:\s+not|n['\u2019]t))\s+"
        rf"(?:an?\s+)?(?P<word>{good})\b{_ENDS}",
        rf"\bI(?:['\u2019]d|\s+would|\s+must)\s+(?P<word>{bad})\s+(?:it|this|the)\b",
    ]
