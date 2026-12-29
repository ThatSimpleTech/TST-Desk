"""What a turn says outside its chat: a scheduled job's report, the reply of ``tst run``.

The chat shows every reply. Whoever waits for the report gets it once: the last
reply before the app's first end-of-turn note, and below it the last later reply
that says something else. A repeat is left out, and of two texts of which one
holds the other the longer one stands. A reply after a call that came back unrun may
be the whole report: when the app asks about that call, it stands above the two. So does
one that the app took for a promise, when no call came after the question.

A reply is what the agent says when it makes no call. What it says beside its
calls is not, except in the message that ticks off the last open step: that text
is often the report. A reply the app sent back to work counts like any other.

Two lines are left out: the one that says how far the goal is met (``goal_end.py``),
in a reply to a note that asked for it, and before that when it is the same line; and
the one that answers the app's question about a step (``goal_steps.py``), which a
``goal_check`` event tells of. With nothing else said, that answer is the report, and
with no reply at all the last words beside a call. A reply that the engine sorted
(``assistant_model`` with ``clean``, TD-5607) has lost both already, so nothing more is
taken out of it after the app asked: a last line that looks like one is the person's.

A corrected report (``corrects``) takes the place of all that was said before it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from .goal_end import read_goal, says_nothing_new, without_goal_line
from .goal_steps import read_answer
from .promise import says_next
from .protocol import DaemonEvent
from .task_list import OPEN_STATUSES
from .work_checks import GATE_CODE

#: The ``todo_loop`` kinds that say the app asked about the work at the turn's end. One of
#: another kind that asks for the goal line does too.
END_NOTES = frozenset({"review_started", "compared"})
#: What stands between a wrong report and the one that takes its place.
CORRECTED = "This replaces the reply above:"


@dataclass(eq=False)
class _Reply:
    later: bool  # it came after the app's first end-of-turn note
    asked: bool  # the app had asked for the goal line
    parts: list[tuple[str | None, str]] = field(default_factory=list)
    beside: bool = False  # said beside calls, on the way
    answers: bool = False  # its first line answers the question about a step
    asked_again: bool = False  # one line, after the first that did not answer it
    ended: bool = False  # the turn's end for the agent; the app told it of an unrun call
    clean: bool = False  # the engine has taken out what is for the app


class TurnReport:
    """Reads one session's events, as objects or as sent, into the latest turn's report."""

    def __init__(self) -> None:
        #: The list has a step to tick off, or none is known yet.
        self._open = True
        self._start()

    def _start(self) -> None:
        #: The app's first end-of-turn note stands: what follows answers it.
        self.noted = False
        #: What follows is set below what the agent had taken for the turn's end.
        self.below = False
        self._goal_asked = False
        self._replies: list[_Reply] = []
        self._before: list[str] = []  # the report that what comes now takes the place of
        self._withdrawn: set[str] = set()
        self._run = 0  # the first of the replies with nothing between them
        self._message: _Reply | None = None  # what the current response says
        # The app took it for a promise, and no call has come since: it was the answer.
        self._promised: _Reply | None = None
        self._speaking = False
        self._response: str | None = None
        #: This response goes on from one that was cut at the output cap.
        self.continues = False
        #: The engine sorted it: its text is all for the person.
        self.clean = False
        #: What is said now takes the place of a report that the person has read.
        self.corrected = False
        self._unrun = False  # a call came back for want of a goal
        # The response of which only the end of its answer about a step is shown.
        self._aside: str | None = None
        self._hidden: dict[str, str] = {}  # what each sorted response said to the app

    def begin_again(self) -> None:
        """A check of the report's words failed: what comes now takes its place, once there is
        something. The app may still wait for the goal line."""
        before, asked = self.parts(), self._goal_asked
        self._start()
        self._before, self._goal_asked = before, asked

    @property
    def aside(self) -> bool:
        """What is being said is only the reason of an answer about a step."""
        return self._message is not None and self._message.clean and self._message.answers

    def _corrects(self) -> None:
        """A new report comes in place of the one that stands; what is said later comes after
        the new one."""
        said = bool(self.parts())
        self.begin_again()
        self.clean, self.corrected, self.below = True, said, True

    def take(self, event: DaemonEvent | Mapping[str, Any]) -> None:
        """The session's next event."""
        get = partial(_field, event)
        kind = get("type")
        if kind == "assistant_delta":
            self._say(get("response_id"), str(get("delta") or ""))
        elif kind == "assistant_reasoning":
            if get("for_app"):
                response, part = str(get("response_id")), str(get("delta") or "")
                self._hidden[response] = self._hidden.get(response, "") + part
                self._aside = None if part.endswith("\n") else response
        elif kind == "assistant_model":
            self._aside = None
            if get("corrects"):
                self._corrects()
                return
            self.clean, self.continues = bool(get("clean")), bool(get("continues"))
            if not self.continues:
                self._message = None
        elif kind == "assistant_retract":
            self._withdraw(str(get("response_id")), again=get("reason") == "nothing_new")
        elif kind == "goal_check" and get("scope") != "goal":
            self._asked(answered=get("answer") != "unanswered")
        elif kind == "todo_loop":
            if get("kind") == "promise_asked":
                self._promised = self._message
                if self._unrun and self._message is not None:
                    self._message.ended, self._unrun, self.below = True, False, True
            self._speaking, self._message = False, None
            self._goal_asked = bool(get("asks_goal"))
            self.noted = self.noted or self._goal_asked or get("kind") in END_NOTES
            self.below = self.below or self.noted
        elif kind == "user_turn":
            self._speaking, self._message = False, None
            if get("steer") is None:
                self._start()
        elif kind == "task_list":
            self._ticked([_field(item, "status") for item in get("items") or ()])
        elif kind in ("tool_call", "tool_result") and get("worker_id") is None:
            # A child's relayed call (TD-5423) is not one of the reply's.
            self._speaking, self._promised = False, None
            self._unrun = self._unrun or get("error_code") == GATE_CODE
            if kind == "tool_call" and self._message is not None:
                self._message.beside = True

    def _say(self, response: str | None, text: str) -> None:
        """Text ends a reply where another response begins, unless that one goes on
        from a reply cut at the output cap. A line of the daemon's own has no id."""
        other = response is not None and response != self._response
        if not self._speaking and not self.continues:
            self._run = len(self._replies)
        if (
            self._message is None
            or not (self._speaking or self.continues)
            or (other and not self.continues)
        ):
            answers = self.clean and response == self._aside
            self._message = _Reply(self.noted, self._goal_asked, clean=self.clean, answers=answers)
            self._replies.append(self._message)
            self.noted = self.noted or self.corrected
        self._message.parts.append((response, text))
        self._speaking = True
        self._response = response or self._response

    def _asked(self, *, answered: bool) -> None:
        """The question about a step is over. After the first of the replies that came
        one right after another, the app had only asked again: a line is an answer."""
        if self._message is None:
            return
        self._message.answers = self._message.answers or (answered and not self._message.clean)
        for again in self._replies[self._run + 1 :]:
            again.asked_again = "\n" not in without_goal_line(self._said(again))

    def _withdraw(self, response: str, *, again: bool) -> None:
        """The app took a text back. One that said the reply before it *again* shows that
        this one was no answer to the question about a step."""
        said = "".join(self._said(r) for r in self._replies if r.parts[-1][0] == response)
        said = f"{said}\n\n{self._hidden.get(response, '')}".strip()
        self._withdrawn.add(response)
        before = next((r for r in reversed(self._replies) if self._said(r)), None)
        if not (again and before and before.asked_again):
            return
        if says_nothing_new(said, self._said(before), ""):
            before.asked_again, before.later = False, self.noted

    def _ticked(self, status: list[str]) -> None:
        """The list as it stands after a call: what stood beside it is a reply when
        that ticked off the last open step."""
        still = not OPEN_STATUSES.isdisjoint(status)
        if self._message is not None and self._open and status and not still:
            self._message.beside = False
        self._open = still

    def parts(self) -> list[str]:
        """The report's parts, none when nothing was said."""
        own = [(r, text) for r in self._replies if not r.beside and (text := self._own(r))]
        first = next((text for r, text in reversed(own) if not r.later), "")
        then = next((text for r, text in reversed(own) if r.later and not holds(first, text)), "")
        # "I'll save it now." alone is no report.
        ended = next((t for r, t in own if r.ended and ("\n" in t or not says_next(t))), "")
        asked = self._own(self._promised) if self._promised is not None else ""
        said: list[str] = []
        for text in filter(None, (ended or asked, first, then)):
            if not any(holds(other, text) for other in said):
                said = [*(other for other in said if not holds(text, other)), text]
        if said:
            return said
        rest = [(r.beside, text) for r in self._replies if (text := self._said(r))]
        alone = [text for beside, text in rest if not beside]
        return alone[-1:] or self._before or [text for _, text in rest[-1:]]

    def text(self) -> str:
        """The report, "" when nothing was said."""
        return "\n\n".join(self.parts())

    def _own(self, reply: _Reply) -> str:
        """What *reply* says to the person."""
        if reply.asked_again:
            return ""
        said = self._said(reply)
        # Of a sorted reply that answers, only the reason is left.
        return ("" if reply.clean else without_first_line(said).strip()) if reply.answers else said

    def _said(self, reply: _Reply) -> str:
        # Text withdrawn after a stall (TD-5159) is not the reply.
        said = "".join(text for response, text in reply.parts if response not in self._withdrawn)
        cut = not (reply.clean and reply.asked) and self._for_app(reply, said)
        return without_goal_line(said) if cut else said.strip()

    def _for_app(self, reply: _Reply, said: str) -> bool:
        """Whether the goal line of *reply*, which *said* this, is not the person's."""
        if reply.asked or (line := read_goal(said)) is None:
            return reply.asked
        asked = ["".join(text for _, text in r.parts) for r in self._replies if r.asked]
        return line in map(read_goal, [*asked, *self._hidden.values()])


def _field(event: object, name: str) -> Any:
    return event.get(name) if isinstance(event, Mapping) else getattr(event, name, None)


def without_first_line(text: str) -> str:
    """*text* without its first line that is not empty."""
    return text.lstrip().partition("\n")[2]


#: Where a sentence or a line ends.
_END = re.compile(r"(?<=[.!?:;])\s+|\s*\n\s*")


def holds(text: str, part: str) -> bool:
    """Whether the sentences and lines of *part* stand in *text*, one after the other."""
    whole, piece = (_END.split(said.strip()) for said in (text, part))
    return any(whole[at : at + len(piece)] == piece for at in range(len(whole)))


def go_on(shown: str, text: str) -> str:
    """The rest of *text* when *shown* ends with how it begins, otherwise all of it."""
    ends = [len(text), *[end.start() for end in _END.finditer(text)][::-1]]
    cut = next((end for end in ends if shown.rstrip().endswith(text[:end])), 0)
    return text[cut:].lstrip()


#: The end of a text that waits: empty lines, and one that is or may become the goal line.
_WAITS = re.compile(r"\s*(?:(?:\n|\A)[\W_]*(?:g|go|goa|goal\b[^\n]*)?\s*)?\Z", re.IGNORECASE)
#: More words than an answer about a step has before the mark that makes it one.
_WORDS = 4


class LiveText:
    """A reply's text as it arrives, without an answer that is for the app.

    *asked*: the app may have asked about a step, so a reply that begins with an
    answer waits until :meth:`answered` or :meth:`let_go`. Empty lines and a goal line
    wait for what comes below them: the report knows whom that line is for.
    """

    def __init__(self, *, asked: bool = False) -> None:
        self._opening = "" if asked else None  # what waits of how the reply begins
        self._waits = ""
        self._begun = False  # part of the reply is out already

    def feed(self, text: str) -> str:
        """What can be shown now that *text* came."""
        if self._opening is not None:
            self._opening += text
            line, whole, _ = self._opening.lstrip().partition("\n")
            if read_answer(line, "item") or not (whole or len(line.split()) > _WORDS):
                return ""
            text, self._opening = self._opening, None
        text = self._waits + text
        # A line that goes on from what is out already is no goal line.
        end = _WAITS.search(f"{'x' * self._begun}{text}")
        shown = text[: end.start() - self._begun] if end is not None else text
        self._waits = text[len(shown) :]
        self._begun = self._begun or bool(shown)
        return shown

    def answered(self) -> str:
        """The app read the first line as its answer: the rest of what waited."""
        rest = without_first_line(self._opening or "")
        self._opening = None
        return self.feed(rest)

    def let_go(self, *, answers: bool = True) -> str:
        """What waited of how the reply begins; not *answers*: unless it is one."""
        waited = self._opening or ""
        if not answers and read_answer(waited, "item"):
            return ""
        self._opening = None
        return self.feed(waited)

    def close(self, *, asked: bool = False) -> str:
        """Another reply comes: the rest of this one. *asked*: see the class."""
        out = self.let_go()
        rest = self._waits.rstrip()
        self._waits, self._begun = self._waits[len(rest) :], False
        self._opening = "" if asked else None
        return out + rest
