"""The native loop's task list (TD-5122).

The model keeps it with the ``task_list`` tool (``tools/task_list.py``).
The session holds the list, and every change logs one ``task_list`` event
with the whole list: the Plan pane and the chat's task strip (what the
phone shows) read the newest one. A compaction carries the list into its
summary (``carry_text``), so a model whose earlier turns were summarized
still sees its plan; the tool call that made the list may be gone.
The newest ``task_list`` event is also the copy a restart reads, so the
daemon logs the list again whenever the log window rotates it out.

After its first list an agent sends only what changed, each item by the number that
the list has for it (TD-5589, :func:`change_list`). A call with no number in it is the
whole list, as before. The event always holds the whole list.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable, Container, Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from .clip_text import keep_start
from .compaction_text import is_fold, is_summary, with_carry
from .protocol import ConversationReset, DaemonEvent, TaskList, TaskListItem, TodoLoop, WorkGoal
from .protocol import ToolCall as ToolCallEvent
from .provider import content_as_text
from .turn_owner import follows_its_chat

if TYPE_CHECKING:
    from .provider import ChatMessage, ToolCall
    from .session import Session

_LABELS = {
    "pending": "pending",
    "in_progress": "in progress",
    "done": "done",
    "blocked": "blocked",
    "dropped": "dropped",
}

#: Statuses that still need work (TD-5459). ``blocked`` and ``dropped`` are closed:
#: the model said why it cannot do the item, or why it is not wanted.
OPEN_STATUSES = frozenset({"pending", "in_progress"})
#: A step in one of these stays on the list until it is done, or dropped with a reason.
UNFINISHED = OPEN_STATUSES | {"blocked"}


def render_item(n: int, item: TaskListItem) -> str:
    """One numbered line, its status in brackets, then its check and note."""
    line = f"{n}. [{_LABELS[item.status]}] {item.content}"
    if item.check:
        line += f" | check: {item.check}"
    if item.note:
        line += f" | {'reason' if item.status in ('blocked', 'dropped') else 'note'}: {item.note}"
    if item.ask:
        line += f" | ask: {item.ask}"
    if item.waits_for:
        line += f" | waits for: {item.waits_for}"
    return line


def said_of(item: TaskListItem) -> str:
    """All that the agent said of *item* beside its name and its check."""
    return " ".join(part for part in (item.note, item.ask, item.waits_for) if part)


def render_tasks(items: Sequence[TaskListItem]) -> str:
    """One numbered line per item, its status in brackets."""
    return "\n".join(render_item(n, item) for n, item in enumerate(items, start=1))


def render_pinned(items: Sequence[TaskListItem]) -> str:
    """The list as every request repeats it (TD-5589): what is open or waits is whole; a
    finished step is its number and its name, a dropped one also says why."""
    closed: dict[str, dict[str, None]] = {
        "done": {"check": None, "note": None},
        "dropped": {"check": None},
    }
    return render_tasks([i.model_copy(update=closed.get(i.status, {})) for i in items])


def open_items(
    items: Sequence[TaskListItem], older: Container[str] = ()
) -> list[tuple[int, TaskListItem]]:
    """The items still to do, numbered from 1, in list order.

    *older* names the steps from before the user's message that the turn has not taken
    up (``TurnTodoLoop.older``): they are nobody's work until a message asks for them.
    """
    return [
        (n, item)
        for n, item in enumerate(items, start=1)
        if item.status in OPEN_STATUSES and item.content not in older
    ]


def next_open(
    items: Sequence[TaskListItem], older: Container[str] = ()
) -> tuple[int, TaskListItem] | None:
    """The item in progress, else the first pending one; none of *older*."""
    found = open_items(items, older)
    for n, item in found:
        if item.status == "in_progress":
            return n, item
    return found[0] if found else None


def progress(items: Sequence[TaskListItem]) -> str:
    """``2 of 5 done``, ``all 3 done``, or ``3 of 5 done, 1 blocked, 1 dropped``."""
    done = sum(1 for item in items if item.status == "done")
    if done == len(items):
        return f"all {done} done"
    text = f"{done} of {len(items)} done"
    for status in ("blocked", "dropped"):
        count = sum(1 for item in items if item.status == status)
        text += f", {count} {status}" if count else ""
    return text


# ── A list that leaves steps out ─────────────────────────────────────────

#: Words that say nothing about which step a text names.
_SMALL_WORDS = frozenset(
    {
        "the",
        "an",
        "and",
        "or",
        "of",
        "for",
        "to",
        "in",
        "on",
        "with",
        "it",
        "its",
        "is",
        "are",
        "any",
        "all",
        "each",
        "every",
        "then",
        "from",
        "by",
        "at",
        "as",
        "into",
        "this",
        "that",
        "be",
    }
)
#: More words that two texts share without being about the same thing (``shares_word``), in the
#: languages the app is used in most: English, German, Spanish.
_COMMON_WORDS = frozenset(
    """
    you our new can now not has had was one two how who why his her she him get got put let yes
    out off use see say too way day may did your have here there when what will they them their
    some more also only just
    die der das den dem des und für von vom ist mit auf ein aus bei zum zur ich wir ihr sie dir
    mir uns nur was wie wer war hat bin man mal neu gut nach über oder aber auch eine einen einer
    eines einem wenn dann noch sind wird werden unser unsere unseren unserer mein meine dein deine
    bitte kannst haben nicht diese dieser dieses diesen durch ohne unter zwischen dass jetzt schon
    los las del por con una uno que más mas sin sus tus mis ese eso esa hay ver voy son fue muy
    para como este esta estos estas sobre desde hasta cuando donde todo toda todos todas pero
    entre porque también tiene tienes puedes puede favor nuestro nuestra nuestros nuestras
    """.split()  # noqa: SIM905 - one word a line would fill two screens
)
_NUMBERED = re.compile(r"^\s*(?:step\s*)?\d+\s*[.):]\s+", re.IGNORECASE)
#: What a list holds: ``TaskList.items``, and the tool's own limit.
LIST_MAX_ITEMS = 50


@dataclass(frozen=True)
class MergedList:
    """A list as it is saved: what the call sent, then the steps it left out."""

    items: list[TaskListItem]
    #: The steps it left out, still on the list.
    kept: list[TaskListItem] = field(default_factory=list)
    #: Steps it only worded anew: the old text and the new.
    reworded: list[tuple[str, str]] = field(default_factory=list)
    #: Steps it left out that a list of ``LIST_MAX_ITEMS`` has no room for.
    no_room: list[TaskListItem] = field(default_factory=list)
    #: The same as ``reworded`` for steps that a list may leave out, as finished ones.
    closed_reworded: list[tuple[str, str]] = field(default_factory=list)
    #: What a call with changes named, as it is on the list now; None for a whole list.
    named: list[TaskListItem] | None = None
    #: Numbers that no item has, sent without a text that says which step it is.
    unknown: list[int] = field(default_factory=list)
    #: New items that came with a number: it, and the text.
    added: list[tuple[int, str]] = field(default_factory=list)
    #: How many finished steps left a full list for new ones, so that the others count anew.
    made_room: int = 0
    #: Whether steps that this call closed hold a place that one of ``no_room`` could have.
    just_closed: bool = False


def _words(text: str) -> frozenset[str]:
    found = re.findall(r"[^\W_]+", _NUMBERED.sub("", text.casefold()))
    return frozenset(word for word in found if word not in _SMALL_WORDS)


def with_room(
    items: Sequence[TaskListItem], more: int, stay: Container[str] = ()
) -> list[TaskListItem]:
    """*items* with room for *more*: closed ones go, nothing is left to do on them. Those
    that *stay* names don't."""
    left = list(items)
    may_go = [i.status in ("done", "dropped") and i.content not in stay for i in items]
    while len(left) + more > LIST_MAX_ITEMS and any(may_go):
        closed = may_go.index(True)
        del left[closed], may_go[closed]
    return left


def merge_left_out(
    before: Sequence[TaskListItem],
    sent: Sequence[TaskListItem],
    keeps: Callable[[TaskListItem], bool],
) -> MergedList:
    """*sent* with the steps of *before* it left out and *keeps* wants on the list.

    A text the list did not have stands for the old step when its words are the same,
    small words and a step number aside. A longer or a shorter text is another step:
    "Settings page" does not finish "Build the settings page and its tests".
    """
    texts = {item.content for item in sent}
    known = {item.content for item in before}
    fresh = {item.content: _words(item.content) for item in sent if item.content not in known}
    kept: list[TaskListItem] = []
    reworded: list[tuple[str, str]] = []
    closed: list[tuple[str, str]] = []
    left_out = [(item, keeps(item)) for item in before if item.content not in texts]
    for item, stays in sorted(left_out, key=lambda pair: not pair[1]):
        words = _words(item.content)
        same = next((text for text, other in fresh.items() if words and words == other), None)
        if same is not None:
            (reworded if stays else closed).append((item.content, same))
            del fresh[same]
        elif stays:
            kept.append(item)
    if any(item.status == "in_progress" for item in sent):
        kept = [
            item.model_copy(update={"status": "pending"}) if item.status == "in_progress" else item
            for item in kept
        ]
    items = with_room(sent, len(kept))
    room = max(0, LIST_MAX_ITEMS - len(items))
    return MergedList([*items, *kept[:room]], kept[:room], reworded, kept[room:], closed)


@dataclass(frozen=True)
class SentItem:
    """One item of a call that changes the list: what it left out, or left empty, is None."""

    n: int | None = None
    content: str | None = None
    status: str | None = None
    check: str | None = None
    note: str | None = None
    ask: str | None = None
    waits_for: str | None = None

    def new(self, content: str) -> TaskListItem:
        """It as a new item of the list."""
        return self.onto(TaskListItem(content=content))

    def onto(self, item: TaskListItem) -> TaskListItem:
        """*item* with what the call says of it. The reason why it was blocked or dropped goes
        with that status. It is the agent's own step from here on."""
        status = self.status or item.status
        note = item.note if status == item.status or not _needs_reason(item.status) else None
        # What it asked for before is over with that status, or once it asks for something else.
        stays = status == item.status and not (self.ask or self.waits_for)
        return TaskListItem.model_validate(
            {
                "content": item.content,
                "status": status,
                "check": self.check or item.check,
                "note": self.note or note,
                **_waiting(
                    status,
                    item.ask if stays else self.ask,
                    item.waits_for if stays else self.waits_for,
                ),
            }
        )


def _needs_reason(status: str) -> bool:
    return status in ("blocked", "dropped")


def _waiting(status: object, ask: str | None, waits_for: str | None) -> dict[str, str | None]:
    """What a blocked item tells the person (TD-5607); no other item tells any of it."""
    blocked = status == "blocked"
    return {"ask": ask if blocked else None, "waits_for": waits_for if blocked else None}


def change_list(
    before: Sequence[TaskListItem],
    sent: Sequence[SentItem],
    shown: Sequence[str] = (),
    *,
    other_job: bool = False,
    keeps: Callable[[TaskListItem], bool] = lambda item: item.status in UNFINISHED,
) -> MergedList | None:
    """*before* with the changes *sent* (TD-5589). What the call does not name stays as it is.

    A number is the one the agent read: *shown* are the names of the list in its request, by
    default the list as it is. A text comes before a number, since an agent that numbers a
    list of its own may count it differently: it is the step it names, else the step with
    that number when the new text still says all that the old one did, else a new item at the
    end. So no step goes unseen. 0 is a new item, unless its text is on the list.

    A call without a number that names steps of the list may be a whole one: the open steps
    that it leaves out and *keeps* wants are ``kept``, so that the answer names them.

    *other_job*: the list is another job's, so a new text is never one of its steps. None when
    the call names none of them: then it is a new list. Raises :class:`ListRefused`.
    """
    items, names = list(before), list(shown or (item.content for item in before))
    # The steps that the call names by their text: no number stands for one of them.
    texts = [entry.content for entry in sent if entry.content is not None]
    by_text = {item.content for item in before if any(same_step(item.content, t) for t in texts)}
    reworded: list[tuple[str, str]] = []
    closed: list[tuple[str, str]] = []
    unknown: list[int] = []
    added: list[tuple[int, str]] = []
    unexplained: list[str] = []
    named: dict[str, None] = {}
    just_closed: set[str] = set()
    found_one = False

    def numbered(n: int | None) -> int | None:
        if not n or n > len(names):
            return None
        if n <= len(items) and items[n - 1].content == names[n - 1]:
            return n - 1
        return next((at for at, i in enumerate(items) if i.content == names[n - 1]), None)

    def step(entry: SentItem) -> tuple[int | None, bool]:
        """Where the step of *entry* is on the list, and whether it has a new text."""
        at, text = numbered(entry.n), entry.content
        if text is None:
            return at, False
        same = [k for k, item in enumerate(items) if same_step(item.content, text)]
        if at in same and items[at].content == text:
            return at, False
        exact = next((k for k in same if items[k].content == text), None)
        if entry.n == 0:
            return exact, False
        if exact is not None or (same and at not in same):
            return exact if exact is not None else same[0], False
        if at is None or at in same:
            return at, at is not None
        now = items[at]
        anew = not other_job and now.content not in by_text and not adds_words(now.content, text)
        # A finished step is not begun again under another name: that is a step of its own.
        begun = now.status not in UNFINISHED and entry.status in UNFINISHED
        return (at, True) if anew and not begun else (None, False)

    for entry in sent:
        at, anew = step(entry)
        found_one = found_one or at is not None
        if at is None and entry.content is None:
            unknown.append(entry.n or 0)
            continue
        if at is None:
            text = entry.content or ""
            items.append(entry.new(text))
            if entry.n and before:
                added.append((entry.n, text))
            was, at = "pending", len(items) - 1
        else:
            old, was = items[at], items[at].status
            if anew and entry.content is not None:
                (reworded if was in UNFINISHED else closed).append((old.content, entry.content))
                names = [entry.content if name == old.content else name for name in names]
                old = old.model_copy(update={"content": entry.content})
            items[at] = entry.onto(old)
        now = items[at]
        named[now.content] = None
        if now.status not in UNFINISHED and was in UNFINISHED:
            just_closed.add(now.content)
        if _needs_reason(now.status) and now.status != was and not entry.note:
            unexplained.append(f"item {entry.n}" if entry.n else f'"{now.content}"')
    if other_job and not found_one and not unknown:
        return None
    if unexplained:
        raise ListRefused(_no_reason(", ".join(unexplained)))
    new = items[len(before) :]
    # What this call finished is looked at first, and the person sees it done.
    old_items = with_room(items[: len(before)], len(new), just_closed)
    room = max(0, LIST_MAX_ITEMS - len(old_items))
    saved = [*old_items, *new[:room]]
    typed = found_one and all(entry.n is None for entry in sent)
    return MergedList(
        saved,
        kept=[item for item in old_items if typed and item.content not in named and keeps(item)],
        reworded=reworded,
        no_room=new[room:],
        closed_reworded=closed,
        named=[item for item in saved if item.content in named],
        unknown=unknown,
        added=[(n, text) for n, text in added if any(i.content == text for i in new[:room])],
        made_room=len(before) - len(old_items),
        just_closed=any(item.content in just_closed for item in old_items),
    )


def marked(merged: MergedList, older: Container[str] = ()) -> list[TaskListItem]:
    """The list as it is saved: an open step of this job that the call left out says that
    the app keeps it open. *older* are the steps from before the user's message."""
    left_out = {
        item.content
        for item in merged.kept
        if item.status in OPEN_STATUSES and item.content not in older and not item.by_app
    }
    return [
        item.model_copy(update={"kept_open": True}) if item.content in left_out else item
        for item in merged.items
    ]


def _numbered(numbers: Sequence[int]) -> str:
    """``item 3`` or ``items 3, 4``."""
    return f"item{'s' if len(numbers) > 1 else ''} {', '.join(str(n) for n in numbers)}"


def same_step(one: str, other: str) -> bool:
    """Whether two texts name the same step: their words are, small ones and a number aside."""
    return one == other or (bool(_words(one)) and _words(one) == _words(other))


#: What comes after the step itself: "the number, which only you have".
_EXPLAINS = re.compile(r"\s[-\u2013\u2014]\s|\u2014|[,;:(]")


def names_step(message: str, step: str) -> bool:
    """Whether *message* names *step*: all its words are in it, small ones aside. What a
    dash, a comma or a bracket sets apart only explains the step."""
    words = _head(step)
    return bool(words) and words <= _words(message)


def _head(text: str) -> frozenset[str]:
    """The words of *text* before what only explains it."""
    return _words(_EXPLAINS.split(_NUMBERED.sub("", text), maxsplit=1)[0]) or _words(text)


#: What can part one need from the next, and how a part starts that only explains the one
#: before it: "the number, which you get on Monday, and I must not make one up".
_PARTS = re.compile(r"\s*[;,]\s*(?:(?:and|plus|also)\s+)?|\s+(?:and|plus)\s+(?:also\s+)?")
_EXPLAINING = re.compile(
    r"(?:as|because|since|so|if)\b|(?:(?:which|that|who|until|once|when|but)\s+)?"
    r"(?:I|you|we|it|they|this|nobody|only|not|still|is|was|will|to be|due|sent|send|expected|"
    r"arriv(?:es|ing)|com(?:es|ing))\b"
    r"(?!.*\b(?:needs?|wants?|also|too|choose|decide|pick|tell|confirm|which|whether|what|how)\b)",
    re.IGNORECASE,
)


def needs_in(text: str) -> list[str]:
    """The needs that *text* names, each with what explains it. In doubt it is one more."""
    needs, start = [], 0
    plain = re.sub(r"\([^()]*\)", lambda found: "x" * len(found[0]), text)
    joints = [*_PARTS.finditer(plain)]
    ends = [*(joint.start() for joint in joints), len(text)]
    for joint, end in zip(joints, ends[1:], strict=True):
        if not _EXPLAINING.match(plain[joint.end() : end]):
            needs.append(text[start : joint.start()])
            start = joint.end()
    return [*needs, text[start:]]


def explained(text: str) -> tuple[str, str]:
    """What *text* names, and what only explains it: "the login", "only you have it"."""
    # A colon inside a word is part of the name: "http://localhost:8080".
    marks = (j for j in _EXPLAINS.finditer(text) if j[0] != ":" or not text[j.end() :][:1].strip())
    words = (j for j in _PARTS.finditer(text) if _EXPLAINING.match(text, j.end()))
    found = [joint for joint in (next(marks, None), next(words, None)) if joint is not None]
    if not found:
        return text, ""
    joint = min(found, key=lambda joint: (joint.start(), -joint.end()))
    why = text[joint.end() :]
    return text[: joint.start()], (why.replace(")", "", 1) if joint[0] == "(" else why).strip()


def same_need(need: str, step: str) -> bool:
    """Whether *need* and *step* name the same thing, whatever explains it in each. Before a
    colon in both the same words are only a label: "Review: home page", "Review: prices"."""
    if same_step(need, step):
        return True
    (one, more), (other, rest) = explained(need), explained(step)
    if not _words(one) or _words(one) != _words(other):
        return False
    label = need[len(one) :][:1] == step[len(other) :][:1] == ":"
    return not label or same_need(more, rest)


def reason_in(need: str, step: str) -> str:
    """What *need* says beside the name of *step*: "Review: prices \u2014 which year?" for
    "Review: prices" says "which year?"."""
    why, rest = explained(need)[1], explained(step)[1]
    name, more = explained(why)
    return more if more and _words(name) == _words(rest) else why


def step_of(need: str, items: Sequence[TaskListItem]) -> TaskListItem | None:
    """The one of *items* that *need* is about, or None. Of several with the same name for it
    ("Website (home page)", "Website (prices)") that is the one that says it already, or else
    shares the most words with it; of equal ones one that is not finished, then the shorter."""

    def near(step: TaskListItem) -> tuple[bool, int, bool, int]:
        words = _words(step.content)
        says_it = not adds_words(need, step.content, said_of(step))
        return says_it, len(_words(need) & words), step.status in UNFINISHED, -len(words)

    return max((i for i in items if same_need(need, i.content)), key=near, default=None)


def adds_words(text: str, *known: str | None) -> bool:
    """Whether *text* has a word, small ones aside, that none of *known* has."""
    return not _words(text) <= _words(" ".join(part or "" for part in known))


def shares_word(text: str, other: str) -> bool:
    """Whether a word that says something is in both: "key", "PDF", or, from four letters on,
    also as a part of a longer one, "photo" and "photos", "Nummer" and "Telefonnummer"."""
    one, two = (
        {word for word in _words(part) - _COMMON_WORDS if len(word) > 2 and not word.isdigit()}
        for part in (text, other)
    )
    return any(a == b or (min(len(a), len(b)) > 3 and (a in b or b in a)) for a in one for b in two)


def older_text(items: Sequence[TaskListItem], older: Container[str]) -> str:
    """Which unfinished items are from before the user's message, and to leave them; or empty."""
    numbers = [
        n
        for n, item in enumerate(items, start=1)
        if item.status in UNFINISHED and item.content in older
    ]
    if not numbers:
        return ""
    return (
        f"From before the user's message: {_numbered(numbers)}. Leave what that message does not "
        "ask for as it is."
    )


def merged_text(merged: MergedList, older: Container[str] = ()) -> str:
    """What the tool result says of the steps a call left out; empty when it left out none."""
    lines: list[str] = []
    left_out = {item.content for item in merged.kept}
    kept = [n for n, item in enumerate(merged.items, 1) if item.content in left_out]
    own = [n for n in kept if merged.items[n - 1].content not in older]
    if own:
        lines.append(
            f"Still on the list, because your list left them out while they were not finished: "
            f"{_numbered(own)}. Work them, or send them closed with the reason in note: blocked if "
            "it cannot be done from here, dropped if it is no longer wanted or another item covers "
            "it."
        )
    if len(own) < len(kept):
        before = [n for n in kept if n not in own]
        lines.append(
            f"Still on the list from before the user's message: {_numbered(before)}. Leave them as "
            "they are, unless that message asks for them (then work them) or replaces them (then "
            "send them as dropped with the reason in note)."
        )
    lines += [
        f'Taken as the same step in new words: "{old}" is now "{new}". If they are two steps, '
        "add the first one again."
        for old, new in merged.reworded
    ]
    if merged.unknown:
        lines.append(
            f"There is no {_numbered(merged.unknown)} on the list, so nothing was saved for it."
        )
    names = [item.content for item in merged.items]
    lines += [
        f'"{text}" is not item {n} on the list, so it was added as item {at}.'
        for n, text in merged.added
        if (at := names.index(text) + 1) != n
    ]
    if merged.made_room:
        lines.append(
            f"The list holds {LIST_MAX_ITEMS} items: the oldest finished ones made room "
            f"({merged.made_room}), so the others have new numbers."
        )
    if merged.no_room:
        left = "; ".join(item.content for item in merged.no_room)
        lines.append(f"The list is full ({LIST_MAX_ITEMS} items), so these are not on it: {left}")
        if merged.just_closed:
            lines.append("Send them with your next call: what you finished now makes room then.")
    return "\n".join(lines)


def saved_text(
    items: Sequence[TaskListItem],
    goal: WorkGoal | None = None,
    *,
    changed: bool = False,
    older: Container[str] = (),
    changes: bool = False,
    pinned: bool = False,
) -> str:
    """The tool result: what the model's list now is.

    *changes*: the call sent only those. *pinned*: the next request shows the list and the
    goal (:func:`pins_list`), so the result says only how far the work is (TD-5589).
    """
    if not items:
        return "Task list cleared."
    head = f"{'Saved' if changes else 'Task list saved'}: {progress(items)}."
    new_goal = "(The goal is new or changed; the user sees the change.)" if changed else ""
    found = next_open(items, older)
    follows = f"Next: {found[0]}. {found[1].content}" if found is not None else ""
    if pinned:
        first = f"{head} {follows}" if follows else head
        return f"{first}\n{new_goal}" if new_goal else first
    aim = [goal_text(goal), new_goal] if goal is not None else []
    return "\n".join(part for part in (head, *aim, render_tasks(items), follows) if part)


def goal_text(goal: WorkGoal) -> str:
    """The goal as the model reads it (TD-5466): three labelled lines."""
    return f"Goal: {goal.request}\nTop quality means: {goal.quality}\nChecked by: {goal.check}"


_GOAL = re.compile(
    r"^Goal: (.{1,600})\nTop quality means: (.{1,600})\nChecked by: (.{1,600})$", re.MULTILINE
)


def goal_in(text: str) -> WorkGoal | None:
    """The first goal that *text* carries as :func:`goal_text` words it."""
    found = _GOAL.search(text)
    if found is None:
        return None
    request, quality, check = found.groups()
    return WorkGoal(request=request, quality=quality, check=check)


def pinned_text(
    items: Sequence[TaskListItem],
    review_round: int = 0,
    goal: WorkGoal | None = None,
    *,
    tail: str | None = None,
    older: Container[str] = (),
    begun: Mapping[str, str] = MappingProxyType({}),
) -> str:
    """The list as it rides at the end of every request (TD-5459).

    It follows any trim or fold, so the plan the model wrote is always in
    view, with one line naming the next open item. The goal heads it
    (TD-5466). *tail* replaces that line, for a list that is not being worked.
    *older*: see :func:`open_items`. *begun*: the steps that already did something, each
    with the check that this line may name (``TurnGoalSteps.begun``).
    """
    head = f"Your todo list ({progress(items)}"
    head += f", review round {review_round})" if review_round else ")"
    found = next_open(items, older)
    before = older_text(items, older)
    if tail is not None:
        pass
    elif found is not None:
        n, item = found
        tail = f"Next open item: {n}. {item.content}"
        if check := begun.get(item.content, item.check):
            tail += f" (check: {check})"
        # "Work it" sent the letters of a step twice that had sent them (TD-5609).
        do = "Finish" if item.kept_open or item.content in begun else "Work"
        tail += f". {do} it, and keep the list current with task_list."
        tail += f" {before}" if before else ""
    elif before:
        tail = f"No item of this job is left to work. {before}"
    else:
        tail = "No item is left to work."
    top = "[Todo list, kept in view by TST Desk]\n"
    if goal is not None:
        top += goal_text(goal) + "\n"
    return f"{top}{head}:\n{render_pinned(items)}\n{tail}"


def pins_list(session: Session) -> bool:
    """Whether each request of this chat ends with its list (``todo_loop.request_messages``).
    Only then may another text leave it out (TD-5589): a helper has none pinned, nor has a
    chat whose ``loop.enforcement`` is ``off`` or ``remind``."""
    loop = session.todo_loop
    if loop is None or follows_its_chat(session):
        return False
    return loop.mode not in ("off", "remind")


def whole_list(items: Sequence[TaskListItem]) -> str:
    """The list with every check and note, for a note that asks to look over finished work.
    Empty when the pinned one says all of it."""
    whole = render_tasks(items)
    return "" if whole == render_pinned(items) else f"The whole list:\n{whole}"


def carry_text(items: Sequence[TaskListItem], goal: WorkGoal | None = None) -> str:
    """What a compaction carries: *items* and *goal*, or the goal alone.

    The app writes a goal without a list (TD-5524). Empty when there is neither.
    """
    if not items:
        return f"Your goal as of this summary:\n{goal_text(goal)}" if goal is not None else ""
    what = "Keep working from it" if open_items(items) else "No item on it is left to work"
    text = (
        f"Your task list as of this summary ({progress(items)}). {what}; a later task_list call "
        "is newer.\n"
    )
    if goal is not None:
        text += goal_text(goal) + "\n"
    return text + render_tasks(items)


#: The last line of a list from before the user's message, until the turn takes it up.
WAITING_LIST = (
    "These {which} items are from before the user's message. If it asks for any of them, "
    "work them and keep the list current with task_list. If it asks for other work, send a list "
    "for that with its goal: the {which} items stay on the list by themselves, so send one only as "
    "dropped with the reason in note, if the message replaces it. If it only asks something, "
    "answer it and leave the list as it is."
)
#: The line below it when a step is blocked: the answer may come many messages later.
WAITS_FOR_ANSWER = (
    "Waiting for the user: {steps}. An answer to that in the message means going on with it."
)


def waiting_text(items: Sequence[TaskListItem]) -> str:
    """A list from before the user's message as a request pins it, or empty when nothing on it
    is open or blocked: a finished list is no plan for the next job, nor is its goal."""
    blocked = [n for n, item in enumerate(items, 1) if item.status == "blocked"]
    names = [*(["open"] if open_items(items) else []), *(["blocked"] if blocked else [])]
    if not names:
        return ""
    waits = f"\n{WAITS_FOR_ANSWER.format(steps=_numbered(blocked))}" if blocked else ""
    return pinned_text(items, tail=WAITING_LIST.format(which=" and ".join(names)) + waits)


#: What a fold's note says of a list that is pinned.
LIST_BELOW = "Your todo list is at the end of every request."


def fold_summary(session: Session) -> str:
    """What a long turn's fold note keeps of the plan (TD-5460).

    The task list as ``carry_text`` writes it, or a line saying there is
    none, so the model knows to write one if work is left. A list the turn
    has not taken up is not its plan, and is pinned to the request while it
    has unfinished items (:func:`waiting_text`).

    A list that every request ends with is not repeated here (TD-5589), only the goal, for
    an edited chat to read (``branch_goal``). A review or a comparison keeps it whole: the
    note that brought the checks and notes of the finished steps may be folded.
    """
    loop = session.todo_loop
    items, goal = session.task_list, session.work_goal
    if loop is not None and loop.old_job:
        items, goal = [], goal if loop.own_goal else None
    if items and pins_list(session) and not (loop and (loop.review_round or loop.compared)):
        return "\n".join(part for part in (carry_text([], goal), LIST_BELOW) if part)
    carried = carry_text(items, goal)
    if items:
        before = older_text(items, loop.older) if loop is not None else ""
        return f"{carried}\n{before}" if before else carried
    missing = "You kept no task list. If work is left, write one with task_list."
    return f"{carried}\n{missing}" if carried else missing


async def set_task_list(
    session: Session, items: Sequence[TaskListItem], goal: WorkGoal | None = None
) -> None:
    """Replace the session's list and goal, and log them, with the rules as they are."""
    session.task_list = list(items)
    session.work_goal = goal
    await log_task_list(session)


async def log_task_list(session: Session) -> None:
    """Log the list, the goal and the rules (TD-5597) as the session has them."""
    await session.event_log.add(
        TaskList(
            session_id=session.id,
            items=list(session.task_list),
            goal=session.work_goal,
            rules=list(session.rules) or None,
            lifted=list(session.lifted_rules) or None,
            seq=1,
        )
    )


#: What fits in each text of an item, as ``TaskListItem`` holds it.
ITEM_MAX_CHARS = {"content": 200, "check": 300, "note": 500, "ask": 300, "waits_for": 300}


def _one_line(value: object) -> str | None:
    """*value* as one line, or None when it is not text or is blank."""
    if not isinstance(value, str):
        return None
    return " ".join(value.split()) or None


def _fitted(field: str, value: object) -> str | None:
    """*value* as one line, cut to what *field* holds."""
    text, limit = _one_line(value), ITEM_MAX_CHARS[field]
    return text if text is None or len(text) <= limit else keep_start(text, limit)


def item_from_call(task: Mapping[str, object]) -> TaskListItem:
    """One item as a ``task_list`` call sent it, each field on one line.

    A newline would break the numbered rendering. A field too long to hold is
    cut (TD-5498): refusing the call lost the status changes in it, and
    :func:`cut_text` tells the model which field it was. Raises
    ``ValidationError``, ``KeyError`` or ``TypeError`` for a bad item.
    """
    return TaskListItem.model_validate(
        {
            "content": _fitted("content", str(task["content"])),
            "status": task["status"],
            "check": _fitted("check", task.get("check")),
            "note": _fitted("note", task.get("note")),
            **_waiting(
                task["status"],
                _fitted("ask", task.get("ask")),
                _fitted("waits_for", task.get("waits_for")),
            ),
        }
    )


class ListRefused(ValueError):
    """Why a ``task_list`` call saves nothing, in words for the model."""


def _no_reason(which: str) -> str:
    return f"A blocked or dropped item needs the reason in note ({which}). Nothing was saved."


def sends_changes(
    session: Session, tasks: Sequence[Mapping[str, object]], goal: Mapping[str, object] | None
) -> bool:
    """Whether a ``task_list`` call changes the list, and leaves the rest as it is (TD-5589).

    A number in it says so. An agent that has sent one in this turn goes on in that way: its
    next call may only add an item, and name none that is there. A goal with no items is a
    new goal for the list.
    """
    if any(task.get("n") is not None for task in tasks):
        return True
    loop = session.todo_loop
    if loop is None or loop.old_job or not session.task_list:
        return False
    return loop.by_number if tasks else goal is not None and pins_list(session)


def only_rules(arguments: Mapping[str, object]) -> bool:
    """Whether a ``task_list`` call is about the rules alone (TD-5597): it names no item and no
    goal, so it leaves the list as it is, and sends none."""
    about_list = arguments.get("tasks") or arguments.get("goal") is not None
    return not about_list and bool(arguments.get("rules") or arguments.get("lifted"))


def read_changes(
    tasks: Sequence[Mapping[str, object]], goal: Mapping[str, object] | None
) -> tuple[list[SentItem], WorkGoal | None]:
    """The items and the goal of a call that changes the list; raises :class:`ListRefused`."""
    sent = [_sent_item(task) for task in tasks]
    if any(not entry.n and entry.content is None for entry in sent):
        raise ListRefused(
            "Every task needs its number n, or some text if it is new. Nothing was saved."
        )
    return sent, _read_goal(goal)


def _sent_item(task: Mapping[str, object]) -> SentItem:
    n, status = task.get("n"), task.get("status")
    return SentItem(
        n=int(n) if isinstance(n, int | float) else None,
        status=status if isinstance(status, str) else None,
        **{name: _fitted(name, task.get(name)) for name in ITEM_MAX_CHARS},
    )


def _read_goal(goal: Mapping[str, object] | None) -> WorkGoal | None:
    try:
        return goal_from_call(goal) if goal is not None else None
    except (ValidationError, KeyError, TypeError):
        raise ListRefused(
            "The goal needs all three parts: request, quality and check. Nothing was saved."
        ) from None


def read_call(
    tasks: Sequence[Mapping[str, object]], goal: Mapping[str, object] | None
) -> tuple[list[TaskListItem], WorkGoal | None]:
    """The items and the goal of a call that sends a whole list; raises :class:`ListRefused`.

    A call with no items sends no goal: an empty list clears the goal.
    """
    try:
        items = [item_from_call(task) for task in tasks]
    except (ValidationError, KeyError, TypeError):
        raise ListRefused("Every task needs some text and a status. Nothing was saved.") from None
    unexplained = [
        n for n, item in enumerate(items, start=1) if _needs_reason(item.status) and not item.note
    ]
    if unexplained:
        numbers = ", ".join(str(n) for n in unexplained)
        raise ListRefused(_no_reason(f"item {numbers}"))
    sent_goal = _read_goal(goal)
    return items, sent_goal if items else None


def cut_text(tasks: Sequence[Mapping[str, object]], *, changes: bool = False) -> str:
    """The line naming each field of *tasks* that was cut; empty when none was."""

    def which(at: int, task: Mapping[str, object]) -> str:
        return f"{'new ' if changes and not task.get('n') else ''}item {task.get('n') or at}"

    cut = [
        f"{which(at, task)}'s {field} ({len(text)} characters, {limit} fit)"
        for at, task in enumerate(tasks, start=1)
        for field, limit in ITEM_MAX_CHARS.items()
        if (text := _one_line(task.get(field))) is not None and len(text) > limit
    ]
    return f"Saved cut short: {', '.join(cut)}." if cut else ""


def goal_from_call(goal: Mapping[str, object]) -> WorkGoal:
    """The goal as a ``task_list`` call sent it, each part on one line (TD-5466).

    Raises ``ValidationError``, ``KeyError`` or ``TypeError`` for a bad goal.
    """
    return WorkGoal.model_validate(
        {
            "request": _one_line(goal["request"]),
            "quality": _one_line(goal["quality"]),
            "check": _one_line(goal["check"]),
        }
    )


_WIDE_BREAK = "\u3002\uff01\uff1f\uff61\uff1b"
_WIDE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef\u3000-\u303f]")
_HINDI = re.compile(r"[\u0900-\u097f]")
_KEEP_END = frozenset("!?…\u061f\u06d4\u0964\u0965")
_SENTENCES = re.compile(
    rf"(?<=[.;!?\u2026\u061b\u061f\u06d4\u0964\u0965{_WIDE_BREAK}])\s+|(?<=[{_WIDE_BREAK}])(?=\S)"
)

#: What the tool's result says of a goal that a review sent anew (TD-5600).
GOAL_STAYS = "(In a review the goal stays as it was. What you added stands in its check.)"
GOAL_FULL = (
    "(In a review the goal stays as it was, and its check has no room for all that you added: "
    "put that on the list as items.)"
)


def _join_check(check: str, part: str) -> str:
    bare = check.rstrip()
    if not bare:
        return part
    last = bare[-1]
    if last in _WIDE_BREAK:
        return f"{bare}{part}"
    if last in _KEEP_END:
        return f"{bare} {part}"
    if _WIDE.search(last):
        return f"{bare}\u3002{part}"
    if _HINDI.search(last):
        return f"{bare}\u0964 {part}"
    return f"{bare.rstrip(' .;')}. {part}"


def grown_goal(goal: WorkGoal, sent: WorkGoal) -> tuple[WorkGoal, str]:
    """*goal* with what *sent*, which a review wrote, adds to its check; and what to say of it,
    "" when that is just what was sent.

    A review that wrote the goal anew measured the work by something else than what the user
    asked for. The request and the quality stay, and so does each check that stood there.
    """
    from .tools.task_list import GOAL_PART_MAX_CHARS  # the tools import this module

    check, full = goal.check, False
    for part in _SENTENCES.split(sent.check):
        if not part or not adds_words(part, check):
            continue
        longer = _join_check(check, part)
        if len(longer) <= GOAL_PART_MAX_CHARS:
            check = longer
        else:
            full = True
    grown = goal.model_copy(update={"check": check})
    return grown, GOAL_FULL if full else "" if grown == sent else GOAL_STAYS


async def note_goal_change(
    session: Session, previous: WorkGoal | None, goal: WorkGoal | None, *, by_app: bool = False
) -> None:
    """Log a goal the model wrote or changed, so it never drifts unseen (TD-5466).

    *by_app*: the app wrote it, from the person's message (TD-5524).
    """
    if goal is None or goal == previous:
        return
    await session.event_log.add(
        TodoLoop(
            session_id=session.id,
            kind="goal_set" if previous is None else "goal_changed",
            goal=goal,
            by_app=by_app,
            seq=1,
        )
    )


#: What a saved call's result begins with: a whole list, or the changes to one (TD-5589).
_SAVED = re.compile(r"Task list (?:saved:.*|cleared\.)|Saved: (?:all )?\d+ (?:of \d+ )?done.*")


def saved_line(text: str) -> str:
    """The line of a ``task_list`` result that says the list was saved, else nothing."""
    found = _SAVED.search(text)
    return found.group() if found is not None else ""


def saved_changes(result: ChatMessage) -> bool:
    """Whether the saved call with this *result* was read as changes to the list."""
    return saved_line(content_as_text(result.content)).startswith("Saved:")


def _saved(result: ChatMessage | None) -> bool:
    text = result.content if result is not None else None
    return isinstance(text, str) and saved_line(text) != ""


# An item as ``render_item`` writes it.
_ITEM_LINE = re.compile(
    r"^\d+\. \[(pending|in progress|done|blocked|dropped)\] (.+?)"
    r"(?: \| check: (.+?))?(?: \| (?:note|reason): (.+?))?"
    r"(?: \| ask: (.+?))?(?: \| waits for: (.+))?$"
)


def _with_kept(
    sent: list[TaskListItem], saved: str, *, kept_open: bool = True
) -> list[TaskListItem]:
    """*sent* and the steps that the result *saved* shows beside them. *kept_open*: the app
    kept the open ones, the call had left them out."""
    texts = {item.content for item in sent}
    items = list(sent)
    for line in saved.splitlines():
        found = _ITEM_LINE.match(line)
        if found is None or found.group(2) in texts:
            continue
        status, content, check, note, ask, waits_for = found.groups()
        status = status.replace(" ", "_")
        items.append(
            TaskListItem.model_validate(
                {
                    "content": content,
                    "status": status,
                    "check": check,
                    "note": note,
                    "ask": ask,
                    "waits_for": waits_for,
                    "kept_open": kept_open and status in OPEN_STATUSES,
                }
            )
        )
    return items[:LIST_MAX_ITEMS]


def saved_call(call: ToolCall, results: Mapping[str | None, ChatMessage]) -> dict[str, Any] | None:
    """The arguments of *call* when it is a ``task_list`` call that was saved."""
    fn = call.function
    if fn is None or fn.name != "task_list" or not _saved(results.get(call.id)):
        return None
    try:
        arguments = json.loads(fn.arguments)
    except ValueError:
        return None
    return arguments if isinstance(arguments, dict) else None


def branch_task_list(
    conversation: Sequence[ChatMessage], carried: Sequence[TaskListItem]
) -> list[TaskListItem]:
    """The list as the branch *conversation* left it (TD-5161).

    Its saved ``task_list`` calls, one after the other: a whole list takes the place of the
    one before it, and a call with changes goes on from there (TD-5589). A compaction summary,
    or a long turn's fold note (TD-5460), stands for *carried*: the note carried a list this
    module does not parse back. A branch with neither never made a list, so it has none.
    """
    results = {m.tool_call_id: m for m in conversation if m.role == "tool"}
    items: list[TaskListItem] = []
    for message in conversation:
        if is_summary(message) or is_fold(message):
            items = list(carried)
        shown = [item.content for item in items]
        for call in message.tool_calls or []:
            saved = saved_call(call, results)
            if saved is None:
                continue
            try:
                items, shown = _after_call(items, saved["tasks"], results[call.id], shown)
            except (KeyError, TypeError, ValueError):
                continue
    return items


def _after_call(
    items: Sequence[TaskListItem],
    tasks: Sequence[Mapping[str, object]],
    result: ChatMessage,
    shown: list[str],
) -> tuple[list[TaskListItem], list[str]]:
    """The list once a call with *tasks* was saved, as its *result* shows it, and the names
    that the numbers of a further call in the same reply stand for."""
    text = content_as_text(result.content)
    if saved_changes(result):
        merged = change_list(items, read_changes(tasks, None)[0], shown)
        assert merged is not None  # only for another job's list
        new = dict([*merged.reworded, *merged.closed_reworded])
        told = _with_kept([], text, kept_open=False)
        return told or merged.items, [new.get(name, name) for name in shown]
    sent = [item_from_call(task) for task in tasks]
    if text.startswith("Task list saved:") and "\n1. [" not in text:
        # The steps it left out are only in the list before it.
        merged = merge_left_out(items, sent, lambda item: item.status in UNFINISHED)
        return marked(merged), shown
    return _with_kept(sent, text), shown


def _logged(conversation: Sequence[ChatMessage], branch: Sequence[DaemonEvent]) -> bool:
    """Whether the log of the *branch* has the newest list that *conversation* tells of. It
    does not have what a version from before a restart did. Without a call it is what a
    summary carried, or there is none."""
    results = {m.tool_call_id: m for m in conversation if m.role == "tool"}
    calls = [
        call.id
        for message in conversation
        for call in message.tool_calls or []
        if saved_call(call, results) is not None
    ]
    if not calls:
        return False
    ran = [e.tool_call_id for e in branch if isinstance(e, ToolCallEvent)]
    return 0 < calls.count(calls[-1]) <= ran.count(calls[-1])


async def follow_branch(session: Session, reset: ConversationReset) -> None:
    """After an edit or a sibling switch, show the branch's own list and goal.

    *reset* is the event that will tell the window of it. Without this, the
    next compaction would carry the abandoned branch's plan into a branch that
    never made it, worded as the plan to keep working from, and the Plan pane
    would keep showing it. A summary made before the edit already does: what
    it carries is the plan of the moment it was made.

    The log has each list whole, so it comes first (TD-5589); the calls are read
    where it does not have them.
    """
    # Imported here: they read notes on the log, which cycles back to the session.
    from .branch_goal import branch_goal, logged_plan
    from .branch_log import branch_events
    from .kept_rules import follow_rules
    from .plan_review import carry_for

    conversation = session.conversation
    events = session.event_log.all_events
    branch = branch_events([*events, reset])
    logged = logged_plan(branch, whole=bool(events) and events[0].seq == 1)
    if logged is not None and _logged(conversation, branch):
        items = list(logged[0])
    else:
        carried = session.task_list if logged is None else logged[0]
        items = branch_task_list(conversation, carried)
    goal = branch_goal(conversation, logged)
    if items != session.task_list:
        # What the abandoned branch's steps fell short in goes with them.
        session.goal_steps = None
    other_rules = follow_rules(session, branch, reset.content)
    if other_rules or items != session.task_list or goal != session.work_goal:
        await set_task_list(session, items, goal)
    at = next((n for n, m in reversed(list(enumerate(conversation))) if is_summary(m)), None)
    if at is not None and logged is not None:
        carry = await asyncio.to_thread(carry_for, session, [*events, reset])
        text = with_carry(content_as_text(conversation[at].content), carry)
        conversation[at] = replace(conversation[at], content=text)


def restore_task_list(session: Session, events: Sequence[DaemonEvent]) -> None:
    """On revive, the list is the newest ``task_list`` event's."""
    newest = next((e for e in reversed(events) if isinstance(e, TaskList)), None)
    if newest is not None:
        session.task_list = list(newest.items)
        session.work_goal = newest.goal
        session.rules = list(newest.rules or [])
        session.lifted_rules = list(newest.lifted or [])


async def keep_task_list_visible(session: Session) -> None:
    """Log the list again when the log window no longer has it.

    The event log keeps the newest events only, so a long session can
    trim its last ``task_list`` away while the list is still current.
    That event is the list's only copy on disk, so the daemon calls this
    as soon as a rotation drops it: a restart then still finds the list,
    and the next compaction still carries it. An attach calls it too, so
    a window attaching never shows an empty Plan pane. A goal without a list,
    as the app writes it (TD-5524), is kept the same way, and so are the rules (TD-5597).
    """
    has_rules = session.rules or session.lifted_rules
    if not session.task_list and session.work_goal is None and not has_rules:
        return
    if any(isinstance(e, TaskList) for e in session.event_log.all_events):
        return
    await log_task_list(session)
