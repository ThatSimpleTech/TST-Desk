"""For whom each piece of the agent's text is (TD-5607).

The app asks the agent two things that no person wants to read: whether a finished step does
its part, answered on the first line of a reply, and at the end how the goal stands, answered
on the last (that answer alone on the first line, with the report below it, goes too). The
agent weighs both in its thinking, and what it writes about them is for the app alone. The
person reads the result.

:func:`sort_reply` is the whole rule, for a reply that has ended. :class:`QuietReply` gives
the same while the reply streams: it holds back only what may still turn out to be for the
app. What is hidden goes to the thinking part, marked ``for_app``; the agent's own
conversation keeps the whole text, and so do the loop's decisions, which read it there.

A reply is never lost: what the rule can't tell is shown.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Literal

from .goal_end import (
    goal_line_begins,
    goal_span,
    is_goal_alone,
    partial_goal_line,
    read_goal,
    report_below_goal,
)
from .goal_steps import read_answer
from .late import late_re as re

#: ``say`` is for the person, ``think`` for the app. ``new``: what follows takes the place of
#: the report above it.
Kind = Literal["say", "think", "new"]
Pieces = list[tuple[Kind, str]]


@dataclass(frozen=True)
class Asked:
    """What the engine knows of a reply before its first letter."""

    #: The app waits for an answer about a step.
    step: bool = False
    #: It has asked for the goal line in this chat.
    goal: bool = False
    #: It asked at the job's end, and a report stands.
    last_check: bool = False
    #: A file changed since that question: then the reply is shown, without the line.
    changed: bool = False
    #: Files changed in this job. If none did, the reply is the work.
    made: bool = True
    #: A file changed, or the person wrote, since they last read something.
    news: bool = False
    #: How many letters the report has that stands.
    stands: int = 0


# ── Sentences ────────────────────────────────────────────────────────────

#: The marks that end a sentence. Chinese and Japanese put no space behind theirs.
_WIDE_ENDS = "\u3002\uff01\uff1f\uff61"
ENDS = f".!?\u2026\u061f\u06d4\u0964\u0965{_WIDE_ENDS}"
#: The marks that end a question, in Arabic, Chinese and Japanese too.
ASKS = "?\u061f\uff1f"
#: What may stand behind the mark: the end of a quotation or a bracket.
CLOSES = "\"')\u201d\u00bb\u300d\u300f\uff09"
_SPACE = re.compile(
    rf"(?<=[{ENDS}])[{CLOSES}]*\s+|(?<=[{_WIDE_ENDS}])[{CLOSES}]*(?=[^{ENDS}{CLOSES}\s])"
)
#: What stands before a full stop that ends no sentence: a number ("3. Mai"), one letter, a
#: short title or abbreviation.
_NO_END = re.compile(
    r"(?:\b\d{1,4}|\b[^\W\d_]|\b(?:dr|mr|mrs|ms|st|no|nr|vs|etc|bzw|ca|usw|sr|sra|srta|dra|"
    r"prof|approx|fig|jan|feb|apr|aug|sept?|oct|okt|nov|dec|dez))\.$",
    re.IGNORECASE,
)
_MONTH = re.compile(
    r"(?:jan|feb|m\u00e4r|mar|apr|ma[iy]|jun|jul|aug|sep|o[ck]t|nov|de[cz]|ene|abr|ago|dic)\w*\b",
    re.IGNORECASE,
)
#: After a number and a full stop ("it says 14. Which one?") these begin a new sentence.
_ASKS = re.compile(
    r"[\u00bf\"'(]*(?:which|what|who|when|where|why|how|is|are|do|does|should|shall|can|may|will|"
    r"welche\w*|was|wer|wann|wo|wie|soll\w*|ist|sind|darf|"
    r"qu\u00e9|cu\u00e1l|qui\u00e9n|cu\u00e1ndo|d\u00f3nde|c\u00f3mo)\b",
    re.IGNORECASE,
)


def _open(text: str) -> bool:
    """Whether a quotation, a bracket or a piece of code has begun in *text* and not ended."""
    quotes = ("\u201e", "\u201c") if "\u201e" in text else ("\u201c", "\u201d")
    pairs = (quotes, ("(", ")"), ("\uff08", "\uff09"), ("\u300c", "\u300d"), ("\u300e", "\u300f"))
    return text.count("`") % 2 == 1 or any(
        text.rfind(begin) > text.rfind(end) for begin, end in pairs if begin in text
    )


def sentences(line: str, *, for_card: bool = False) -> list[str]:
    """The sentences of one line, with nothing cut out. In doubt after a number one ends:
    what is cut off there is shown. The card (*for_card*) makes one of them, so for it a number
    ends one only before a question, and nothing does before a small letter ("Inc. before")."""
    found: list[str] = []
    start = 0
    for gap in _SPACE.finditer(line):
        short = _NO_END.search(line[max(0, gap.start() - 12) : gap.start()])
        after = line[gap.end() :]
        if short is not None and not (
            short.group()[0].isdigit()
            and (
                _ASKS.match(after)
                if for_card
                else not after[:1].islower() and not _MONTH.match(after)
            )
        ):
            continue
        if _open(line[: gap.end()]) or (
            after[:1].islower() and (for_card or line[: gap.start()].endswith("\u2026"))
        ):
            continue
        found.append(line[start : gap.end()].strip())
        start = gap.end()
    rest = line[start:].strip()
    return [*found, rest] if rest else found


# ── The rule, for a reply that has ended ─────────────────────────────────

#: The line above a report that takes the last one's place, with a few words before it, or
#: with the report behind it.
_NEW_REPLY = re.compile(
    r"^[^\w\n]*(?:[\w'\u2019]+[ \t]+){0,4}"
    r"(?:new[ \t]+reply|nueva[ \t]+respuesta|neue[ \t]+antwort)\b"
    r"[*_`\"' \t]*(?::[*_`]*|$)\s*",
    re.IGNORECASE | re.MULTILINE,
)
#: From here on a sentence that began as an answer tells what does not work.
_BUT = re.compile(
    r"(?<=[,;\u2013\u2014-])\s*(?=(?:but|however|except|although|though|yet|pero|aunque|salvo|"
    r"excepto|aber|allerdings|jedoch|nur|au\u00dfer)\b)",
    re.IGNORECASE,
)
#: In the last check: it speaks to the person, or says that something it wrote was wrong.
_TELLS = re.compile(
    r"\?(?=[\"')\s]|\Z)|\byou (?:should|need to|must|have to) know\b"
    r"|\b(?:please|careful|beware|warning)\b"
    r"|\b(?:my|the) (?:last|previous|earlier|first) (?:reply|report|answer)\b.{0,40}"
    r"\b(?:wrong|mistake|incorrect|error|not right|said)\b"
    r"|\bI (?:was wrong|made a mistake|got .{0,30} wrong|misread|miscounted|overlooked)\b"
    r"|,? not \d"
    r"|\b(?:debes|deber[i\u00ed]as|tienes que) saber\b|\bme equivoqu[e\u00e9]\b"
    r"|\b(?:du solltest|sie sollten) wissen\b|\bich habe mich (?:geirrt|vertan)\b",
    re.IGNORECASE,
)
#: In the last check: it tells how the work was checked or compared, as it was asked to.
_CHECKS = re.compile(
    r"\b(?:re-?)?(?:check|verif|test|confirm|compar|review|inspect|screenshot|grep)"
    r"|\bre-?(?:ran|run|read|render)|\bexit (?:code|status|0)|\bpass(?:ed|es)?\b|\bfresh"
    r"|\b(?:goal|punch list|request(?:ed|s)?|bar)\b"
    r"|\bnothing (?:\w+ )?(?:changed|to (?:fix|change))"
    r"|\bunchanged\b|\bstill (?:stands?|holds?)\b"
    r"|\b(?:comprob|comprueb|verific|revis|prueba|captura|objetivo|sin cambios|compar)"
    r"|(?:pr\u00fcf|kontroll|getestet|vergl[ie]i?ch|best\u00e4tig|bildschirm|\bziel|unver\u00e4ndert)",
    re.IGNORECASE,
)
_CODE = re.compile(r"`[^`]*`")


def _less(reply: str, beside: str, stands: int) -> bool:
    """Whether *beside*, the words of *reply* without the goal line, can't be a result that the
    person has yet to read. What is longer than the report that stands may be the report
    itself; and where the goal is not met, the words may say what does not work."""
    line = read_goal(reply)
    return len(beside.strip()) <= stands and line is not None and line.state == "met"


def _upper(text: str) -> str:
    return text[:1].upper() + text[1:]


def _without_line(reply: str) -> str:
    span = goal_span(reply)
    return reply if span is None else f"{reply[: span[0]]}\n{span[2]}"


def _answers(line: str) -> bool:
    return read_answer(line, "item") is not None


def _opening(reply: str, asked: Asked, *, news: bool = False) -> tuple[str, str] | None:
    """The first line of *reply*, for the app and for the person, when it answers the app's
    question about a step.

    Taken out is the sentence with the answer in it. A question is shown whole, and so is what
    follows a "but". *news*: files changed since the person last read something. Then the
    reason stays when nothing else stands in the reply.
    """
    line, _, rest = reply.lstrip().partition("\n")
    found = read_answer(line, "item")
    if found is None:
        return None
    first, *more = sentences(line)
    if any(mark in first for mark in ASKS):
        return None
    left = " ".join(more)
    but = _BUT.search(first)
    if but:
        left = f"{_upper(first[but.end() :])} {left}".strip()
        first = first[: but.start()]
    if news and not left and not (_without_line(rest) if asked.goal else rest).strip():
        line, reason = line.rstrip(), found[1]
        return (line[: len(line) - len(reason)], _upper(reason)) if reason else (line, "")
    return first, left


def answers_step(reply: str) -> bool:
    """Whether *reply* begins with an answer to the question about a step."""
    return _answers(reply.lstrip().partition("\n")[0])


def _behind_answer(reply: str, left: str) -> str:
    """What stays of *reply* for the person when *left* does of its first line."""
    rest = reply.lstrip().partition("\n")[2].lstrip("\n")
    return "\n".join(filter(None, (left, rest)))


def sort_reply(
    reply: str,
    asked: Asked,
    *,
    calls: bool = False,
    cut: bool = False,
    repeat: bool = False,
    first: bool = True,
) -> Pieces:
    """For whom each piece of *reply* is. *calls*: tool calls came with it. *cut*: the output
    limit or Stop ended it. *repeat*: it only says the report or the app's note again
    (:func:`tstd.goal_end.says_nothing_new`). *first*: it begins with its first line."""
    if asked.last_check:
        found = _NEW_REPLY.search(reply)
        if found:
            rest = sort_reply(reply[found.end() :], Asked(goal=True), calls=calls, cut=cut)
            if any(kind == "say" for kind, _ in rest):
                return [("think", reply[: found.end()]), ("new", ""), *rest]
            return [("think", reply)]
    if first and (asked.goal or asked.last_check) and not (asked.step and answers_step(reply)):
        begins = report_below_goal(reply)
        if begins is not None:
            below = replace(asked, step=False)
            sorted_below = sort_reply(
                reply[begins:], below, calls=calls, cut=cut, repeat=repeat, first=False
            )
            return [("think", reply[:begins]), *sorted_below]
    if asked.last_check and not asked.changed:
        beside = _without_line(reply)
        if (
            not (calls or cut or repeat)
            and beside.strip()
            and (
                not asked.made
                or _TELLS.search(_CODE.sub("", beside))
                or not (_CHECKS.search(beside) or _less(reply, beside, asked.stands))
            )
        ):
            return sort_reply(reply, Asked(step=asked.step, goal=True), first=False)
        if (
            calls
            or cut
            or repeat
            or not reply.strip()
            or read_goal(reply) is not None
            or (asked.step and _opening(reply, asked) is not None)
        ):
            return [("think", reply)] if reply else []
        # It answered something else than it was asked: that is for the person.
        return [("say", reply)]
    out: Pieces = []
    if asked.step:
        parts = _opening(reply, asked, news=asked.news and not calls and not cut)
        if parts:
            newline = "\n" if "\n" in reply.lstrip() else ""
            out.append(("think", parts[0] + newline))
            reply = _behind_answer(reply, parts[1])
    span = goal_span(reply) if asked.goal else None
    if span is None and asked.goal and cut:
        begin = partial_goal_line(reply)
        span = (begin, len(reply), "") if begin is not None else None
    if span is None:
        return [*out, ("say", reply)] if reply.strip() else out
    begin, end, words = span
    shown = reply[:begin].rstrip()
    if words:
        shown = f"{shown}\n\n{words}" if shown.strip() else words
    if reply[end:].strip():  # the end of the code block that the line stands in
        shown += reply[end:].rstrip()
    if shown.strip():
        out.append(("say", shown))
    line = reply[begin:end]
    if words:  # each letter stands on one side only
        at = line.lower().rfind(words.lower())
        line = line[:at] + line[at + len(words) :]
    return [*out, ("think", line)]


def said(pieces: Iterable[tuple[Kind, str]]) -> str:
    """What of *pieces* the person reads."""
    return "".join(text for kind, text in pieces if kind == "say")


# ── The same while the reply streams ─────────────────────────────────────

_LABELS = ("goal", "the goal is met", "objetivo", "ziel")
_LABEL_CHARS = max(map(len, _LABELS))
_MARKS = re.compile(r"[\W_]*")
#: The end of a sentence, behind which the goal line may stand too.
_BEHIND = re.compile(r"[.!?:;)\u2026](?=[ \t]+[*_`]{0,3})")
_BEHIND_MARKS = re.compile(r"[ \t]+[*_`]{0,3}")
_ENDS = re.compile(r"[.!?:;)\u2026][ \t]*[*_`]{0,3}\Z")
_FENCE = re.compile(r"[ \t]*(?:`{3,}|~{3,})")
#: A first line of so few words may still become "Not closer, keep: ...".
_FEW_WORDS = 4
#: While more letters than this wait for their side, they are read again only when they have
#: grown by a fiftieth; and of a line with more letters out, only the end is kept. A reply of
#: one long line took minutes without that.
_LONG = 2_000
_GROWN = 50
#: So much of what is out stays in front of the rest: the end of a sentence tells something.
_LEFT_OF_IT = 200


def _is_label(text: str) -> bool:
    """Whether *text* begins as a line about the goal does, as far as it goes."""
    begin = text[:_LABEL_CHARS].lower()
    return any(label.startswith(begin) or begin.startswith(label) for label in _LABELS)


def _may_begin(line: str, given: int) -> int | None:
    """Where the goal line is, or may still come, in the last line of a reply; None when it
    can't. What stands before *given* is out already."""
    marks = _MARKS.match(line)
    if _is_label(line[marks.end() if marks else 0 :]):
        return 0
    for end in _BEHIND.finditer(line, max(0, given - 1)):
        marks = _BEHIND_MARKS.match(line, end.end())
        if marks and _is_label(line[marks.end() :]):
            return end.end()
    last = _ENDS.search(line, max(0, given - 5))
    return last.start() + 1 if last else None


def _solid(text: str) -> int:
    """Where the last line of *text* that holds words ends. A rule, an empty line or the mark
    of a code block may still belong to the goal line below it."""
    end = len(text.rstrip())
    while end:
        start = text.rfind("\n", 0, end) + 1
        line = text[start:end]
        if re.search(r"[\w|]", line) and not _FENCE.match(line):
            return end
        end = len(text[:start].rstrip())
    return 0


class QuietReply:
    """One reply while it streams. :meth:`feed` gives what is certain, :meth:`close` the rest.

    A reply that the output limit cut goes on in the next one: :meth:`going_on` gives the
    sorting for that, so that a goal line cut in two is still one line.
    """

    def __init__(self, asked: Asked) -> None:
        self.asked = asked
        self._parts: list[str] = []
        self._said: list[str] = []  # what the person has of it
        self._ruled: list[str] = []  # of that, what the rule gives them as far as it is known
        self._fresh: list[str] = []  # what came since the last look
        self._fresh_chars = self._chars = 0
        self._thought = ""  # what went to the app
        self._cut_line = ""  # the goal line that the cut left unfinished
        self._own = 0  # how many of the parts came before the cut
        self._new = False  # "New reply:" has come
        self._new_said = False
        self._head = asked.last_check or asked.step  # how it begins is still open
        self._top = True  # whether its first line answers about the goal, above a report
        self._beside = 0  # how much of that line a cut let out, before a report had begun
        self._above = 0  # the same, once such a report has begun: it is no part of it
        self._line = ""  # from the beginning of the last line that is out
        self._given = 0  # how much of that is out
        self._fenced = False  # a code block had begun before that line
        self._in_line: list[str] = []  # like _ruled, when the line that the cut left goes on

    @property
    def whole(self) -> str:
        return "".join(self._parts)

    @property
    def shown(self) -> str:
        return "".join(self._said)

    def feed(self, text: str) -> Pieces:
        """What is new for the person and can't be changed by anything that comes."""
        self._parts.append(text)
        self._fresh.append(text)
        self._fresh_chars += len(text)
        self._chars += len(text)
        waiting = len(self._line) - self._given
        if self._head or self._cut_line:
            waiting = self._chars - self._fresh_chars
        if waiting > _LONG and self._fresh_chars * _GROWN < waiting:
            return []
        return self._look()

    def _look(self) -> Pieces:
        text, self._fresh, self._fresh_chars = "".join(self._fresh), [], 0
        if self._cut_line:
            text = self._own_text()
            if "\n" not in text.strip():
                return []  # whether the line that was cut goes on is told by the end of it
            if self._begins_anew():
                self._line = self._line[: len(self._line) - len(self._cut_line)]
                self._given = min(self._given, len(self._line))
                self._parts = [self._joined()]
                text = f"\n{text}"
            self._cut_line = ""
            self._ruled = [*self._in_line]
        out: Pieces = []
        if self._head:
            body = self._begun()
            if body is None:
                return []
            self._head = False
            text = body
            if self._said:  # it was cut before that was known
                self._given = self._out_of(body)
                self._ruled = [body[: self._given]]
        self._line += text
        if not (self.asked.goal or self._new):
            fresh, self._line, self._given = self._line[self._given :], "", 0
            return self._say(fresh, out)
        if self._top:
            begins = self._below_goal()
            if begins is None:
                return out
            self._top = False
            if begins:
                self._line = self._line[begins:]
                self._above = self._beside
                if self._above == len(self.shown):
                    self._ruled = []
                self._given = self._out_of(self._line)  # it was cut before that was known
                self._ruled = [self._line[: self._given]]
        end = _solid(self._line[: self._held()])
        if end <= self._given:
            return out
        fresh = self._line[self._given : end]
        self._given = end
        self._forget_lines()
        return self._say(fresh, out)

    def _say(self, text: str, out: Pieces) -> Pieces:
        if not text:
            return out
        if self._new and not self._new_said:
            self._new_said = True
            above = self.whole
            found = _NEW_REPLY.search(above)
            line = above[: found.end()] if found else ""
            out += [("think", line[_same(line, self._thought) :]), ("new", "")]
            self._thought = line
        self._said.append(text)
        self._ruled.append(text)
        return [*out, ("say", text)]

    def _out_of(self, text: str) -> int:
        """How much of *text* the person has, all from its beginning. What a cut has let out
        may count or not: "Go" turned out to be the goal line, or not to be it."""
        return max(_same(text, "".join(self._ruled)), _same(text, self.shown[self._above :]))

    def _begun(self) -> str | None:
        """What the reply begins with for the person, or None while that is open."""
        whole = self.whole
        if self.asked.last_check:
            found = _NEW_REPLY.search(whole)
            if found is None or not whole[found.end() :].strip():
                return None  # kept until the end: then it is given once, to one side
            self._new = True
            return whole[found.end() :]
        line, newline, rest = whole.lstrip().partition("\n")
        answer = _answers(line)
        if (answer or len(line.split()) <= _FEW_WORDS) and not (newline and rest.strip()):
            return None
        parts = _opening(whole, self.asked) if answer else None
        self._top = self._top and not answer
        return whole if parts is None else _behind_answer(whole, parts[1])

    def _below_goal(self) -> int | None:
        """Where the reply begins for the person when its first line only says how the goal
        stands, above a report, 0 when it doesn't, or None while that is open."""
        line, newline, _ = self._line.lstrip().partition("\n")
        if not newline:
            marks = _MARKS.match(line)
            return None if _is_label(line[marks.end() if marks else 0 :]) else 0
        if not is_goal_alone(line):
            return 0
        # A line that has not ended may still belong to the answer: "Not done: nothing".
        return report_below_goal(self._line[: self._line.rfind("\n") + 1])

    def _held(self) -> int:
        """From where on the text may be the goal line."""
        text = self._line
        start = text.rfind("\n") + 1
        holds = [len(text)]
        at = _may_begin(text[start:], self._given - start)
        if at is not None:
            holds.append(start + at)
        # A code block that began further up: the line inside it is taken out alone.
        above = "```\nx\n" if self._fenced else ""
        # Also without the last line, which may be the next goal line, and without the mark of a
        # code block that it may stand in.
        before = text[: max(0, start - 1)]
        for part in {text, before, text[: _solid(text)], text[: _solid(before)]}:
            begin = goal_line_begins(above + part)
            if begin is None:
                continue
            span = goal_span(above + part)
            holds.append((begin if span is None else span[0]) - len(above))
        return max(0, min(holds))

    def _forget_lines(self) -> None:
        """Drop the lines that are out: nothing below them changes with them."""
        start = self._line.rfind("\n", 0, self._given) + 1
        gone = self._line[:start]
        if gone:
            fences = sum(1 for line in gone.split("\n") if _FENCE.match(line))
            self._fenced ^= fences % 2 == 1
            self._line, self._given = self._line[start:], self._given - start
        if self._given > _LONG:  # "x": words stood before it, so no line begins here
            self._line = f"x{self._line[self._given - _LEFT_OF_IT :]}"
            self._given = _LEFT_OF_IT + 1

    def going_on(self) -> QuietReply:
        """The sorting for the reply that goes on where this one was cut."""
        later = QuietReply(self.asked)
        later._parts, later._said = [*self._parts], [*self._said]
        later._ruled, later._in_line = [*self._ruled], [*self._in_line]
        later._chars = self._chars
        later._new, later._new_said = self._new, self._new_said
        later._head, later._top = self._head, self._top
        later._beside, later._above = self._beside, self._above
        if self._top and report_below_goal(self._line or self.whole) is None:
            later._beside = len(self.shown)
        line = self._line
        if self._cut_line:  # cut once more before that line ended
            before = line[: len(line) - len(self._cut_line)] if self._begins_anew() else line
            line = f"{before}\n{self._own_text()}" if before != line else line + self._own_text()
            later._parts = [self._joined()]
        later._line, later._given = line, min(self._given, len(line))
        later._fenced, later._thought = self._fenced, self._thought
        later._own = len(later._parts)
        if (self.asked.goal or self._new) and not self._head:
            begin = partial_goal_line(line)
            later._cut_line = "" if begin is None else line[begin:]
            if begin is None:
                later._ruled = [*self._in_line]
        return later

    def _own_text(self) -> str:
        return "".join(self._parts[self._own :])

    def _begins_anew(self) -> bool:
        """Whether the agent wrote a goal line anew that the cut had left unfinished."""
        return goal_line_begins(self._own_text().strip().partition("\n")[0]) == 0

    def _joined(self) -> str:
        """The whole text, without such an unfinished line: it is out, on the app's side."""
        if not self._cut_line or not self._begins_anew():
            return self.whole
        before = "".join(self._parts[: self._own])
        return f"{before[: len(before) - len(self._cut_line)]}\n{self._own_text()}"

    def close(self, *, calls: bool = False, cut: bool = False, repeat: bool = False) -> Pieces:
        """The reply ended: what was held, each letter to one side."""
        out: Pieces = self._look() if self._fresh else []
        pieces = sort_reply(self._joined(), self.asked, calls=calls, cut=cut, repeat=repeat)
        # What is out already. Were it ever something else than the beginning of what the rule
        # says now, the person reads all that differs.
        thought = "".join(text for kind, text in pieces if kind == "think")
        out_already = {
            "say": self._out_of(said(pieces)),
            "think": len(self._thought) if thought.startswith(self._thought) else 0,
        }
        before = len(self._ruled)
        for kind, text in pieces:
            if kind == "new":
                if self._new_said:
                    continue
                self._new_said = True
            else:
                skip = min(out_already[kind], len(text))
                out_already[kind] -= skip
                text = text[skip:]
                if not text:
                    continue
                if kind == "say":
                    self._said.append(text)
                    self._ruled.append(text)
            out.append((kind, text))
        if not self._cut_line:
            # Should the reply go on: so much of the line that is kept is out now as well.
            rest = _same(self._line[self._given :], "".join(self._ruled[before:]))
            self._in_line = [*self._ruled[:before], self._line[self._given : self._given + rest]]
            self._given += rest
        self._ruled, self._thought = [said(pieces)], thought
        return out


def _same(text: str, other: str) -> int:
    """How many letters *text* and *other* begin with that are the same."""
    if text.startswith(other):
        return len(other)
    return next((n for n, (a, b) in enumerate(zip(text, other, strict=False)) if a != b), len(text))
