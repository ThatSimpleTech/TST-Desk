"""The native loop's task list (TD-5122).

The model keeps it with the ``task_list`` tool (``tools/task_list.py``).
The session holds the list, and every change logs one ``task_list`` event
with the whole list: the Plan pane and the chat's task strip (what the
phone shows) read the newest one. A compaction carries the list into its
summary (``carry_text``), so a model whose earlier turns were summarized
still sees its plan; the tool call that made the list may be gone.
The newest ``task_list`` event is also the copy a restart reads, so the
daemon logs the list again whenever the log window rotates it out.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Container, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from .compaction_text import is_fold, is_summary, with_carry
from .protocol import ConversationReset, DaemonEvent, TaskList, TaskListItem, TodoLoop, WorkGoal
from .provider import content_as_text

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
    return line


def render_tasks(items: Sequence[TaskListItem]) -> str:
    """One numbered line per item, its status in brackets."""
    return "\n".join(render_item(n, item) for n, item in enumerate(items, start=1))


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


def _words(text: str) -> frozenset[str]:
    found = re.findall(r"[^\W_]+", _NUMBERED.sub("", text.casefold()))
    return frozenset(word for word in found if word not in _SMALL_WORDS)


def with_room(items: Sequence[TaskListItem], more: int) -> list[TaskListItem]:
    """*items* with room for *more*: closed ones go first, nothing is left to do on them."""
    left = list(items)
    while len(left) + more > LIST_MAX_ITEMS:
        closed = next((n for n, i in enumerate(left) if i.status in ("done", "dropped")), None)
        if closed is None:
            break
        del left[closed]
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
        says_it = not adds_words(need, step.content, step.note)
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
    kept = range(len(merged.items) - len(merged.kept) + 1, len(merged.items) + 1)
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
    if merged.no_room:
        names = "; ".join(item.content for item in merged.no_room)
        lines.append(f"The list is full ({LIST_MAX_ITEMS} items), so these are not on it: {names}")
    return "\n".join(lines)


def saved_text(
    items: Sequence[TaskListItem],
    goal: WorkGoal | None = None,
    *,
    changed: bool = False,
    older: Container[str] = (),
) -> str:
    """The tool result: what the model's list now is."""
    if not items:
        return "Task list cleared."
    text = f"Task list saved: {progress(items)}.\n"
    if goal is not None:
        text += goal_text(goal) + "\n"
        if changed:
            text += "(The goal is new or changed; the user sees the change.)\n"
    text += render_tasks(items)
    found = next_open(items, older)
    if found is not None:
        text += f"\nNext: {found[0]}. {found[1].content}"
    return text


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
) -> str:
    """The list as it rides at the end of every request (TD-5459).

    It follows any trim or fold, so the plan the model wrote is always in
    view, with one line naming the next open item. The goal heads it
    (TD-5466). *tail* replaces that line, for a list that is not being worked.
    *older*: see :func:`open_items`.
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
        if item.check:
            tail += f" (check: {item.check})"
        tail += ". Work it, and keep the list current with task_list."
        tail += f" {before}" if before else ""
    elif before:
        tail = f"No item of this job is left to work. {before}"
    else:
        tail = "No item is left to work."
    top = "[Todo list, kept in view by TST Desk]\n"
    if goal is not None:
        top += goal_text(goal) + "\n"
    return f"{top}{head}:\n{render_tasks(items)}\n{tail}"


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


def fold_summary(session: Session) -> str:
    """What a long turn's fold note keeps of the plan (TD-5460).

    The task list as ``carry_text`` writes it, or a line saying there is
    none, so the model knows to write one if work is left. A list the turn
    has not taken up is not its plan, and is pinned to the request while it
    has unfinished items (:func:`waiting_text`).
    """
    loop = session.todo_loop
    items, goal = session.task_list, session.work_goal
    if loop is not None and loop.old_job:
        items, goal = [], goal if loop.own_goal else None
    carried = carry_text(items, goal)
    if items:
        before = older_text(items, loop.older) if loop is not None else ""
        return f"{carried}\n{before}" if before else carried
    missing = "You kept no task list. If work is left, write one with task_list."
    return f"{carried}\n{missing}" if carried else missing


async def set_task_list(
    session: Session, items: Sequence[TaskListItem], goal: WorkGoal | None = None
) -> None:
    """Replace the session's list and goal, and log them."""
    session.task_list = list(items)
    session.work_goal = goal
    await session.event_log.add(
        TaskList(session_id=session.id, items=list(items), goal=goal, seq=1)
    )


#: What fits in each text of an item, as ``TaskListItem`` holds it.
ITEM_MAX_CHARS = {"content": 200, "check": 300, "note": 500}


def _one_line(value: object) -> str | None:
    """*value* as one line, or None when it is not text or is blank."""
    if not isinstance(value, str):
        return None
    return " ".join(value.split()) or None


def _fitted(field: str, value: object) -> str | None:
    """*value* as one line, cut to what *field* holds."""
    text, limit = _one_line(value), ITEM_MAX_CHARS[field]
    return text if text is None or len(text) <= limit else text[: limit - 1] + "…"


def item_from_call(task: dict[str, object]) -> TaskListItem:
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
        }
    )


class ListRefused(ValueError):
    """Why a ``task_list`` call saves nothing, in words for the model."""


def read_call(
    tasks: Sequence[dict[str, object]], goal: dict[str, object] | None
) -> tuple[list[TaskListItem], WorkGoal | None]:
    """The items and the goal a ``task_list`` call sends; raises :class:`ListRefused`.

    A call with no items sends no goal: an empty list clears the goal.
    """
    try:
        items = [item_from_call(task) for task in tasks]
    except (ValidationError, KeyError, TypeError):
        raise ListRefused("Every task needs some text. Nothing was saved.") from None
    unexplained = [
        n
        for n, item in enumerate(items, start=1)
        if item.status in ("blocked", "dropped") and not item.note
    ]
    if unexplained:
        numbers = ", ".join(str(n) for n in unexplained)
        raise ListRefused(
            f"A blocked or dropped item needs the reason in note (item {numbers}). "
            "Nothing was saved."
        )
    try:
        sent_goal = goal_from_call(goal) if goal is not None else None
    except (ValidationError, KeyError, TypeError):
        raise ListRefused(
            "The goal needs all three parts: request, quality and check. Nothing was saved."
        ) from None
    return items, sent_goal if items else None


def cut_text(tasks: Sequence[dict[str, object]]) -> str:
    """The line naming each field of *tasks* that was cut; empty when none was."""
    cut = [
        f"item {n}'s {field} ({len(text)} characters, {limit} fit)"
        for n, task in enumerate(tasks, start=1)
        for field, limit in ITEM_MAX_CHARS.items()
        if (text := _one_line(task.get(field))) is not None and len(text) > limit
    ]
    return f"Saved cut short: {', '.join(cut)}." if cut else ""


def goal_from_call(goal: dict[str, object]) -> WorkGoal:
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


_SAVED = re.compile(r"Task list (?:saved:.*|cleared\.)")


def saved_line(text: str) -> str:
    """The line of a ``task_list`` result that says the list was saved, else nothing."""
    found = _SAVED.search(text)
    return found.group() if found is not None else ""


def _saved(result: ChatMessage | None) -> bool:
    text = result.content if result is not None else None
    return isinstance(text, str) and saved_line(text) != ""


# An item as ``render_item`` writes it.
_ITEM_LINE = re.compile(
    r"^\d+\. \[(pending|in progress|done|blocked|dropped)\] (.+?)"
    r"(?: \| check: (.+?))?(?: \| (?:note|reason): (.+))?$"
)


def _with_kept(sent: list[TaskListItem], saved: str) -> list[TaskListItem]:
    """*sent* and the steps that the result *saved* shows the app kept on the list."""
    texts = {item.content for item in sent}
    items = list(sent)
    for line in saved.splitlines():
        found = _ITEM_LINE.match(line)
        if found is None or found.group(2) in texts:
            continue
        status, content, check, note = found.groups()
        status = status.replace(" ", "_")
        items.append(
            TaskListItem.model_validate(
                {
                    "content": content,
                    "status": status,
                    "check": check,
                    "note": note,
                    "kept_open": status in OPEN_STATUSES,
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

    The newest ``task_list`` call the branch made and saved wins, as its result
    shows it: steps the call left out stayed on the list. A branch
    whose newest record is a compaction summary, or a long turn's fold
    note (TD-5460), has *carried*: the note carried a list this module
    does not parse back. A branch with neither never made a list, so it
    has none.
    """
    results = {m.tool_call_id: m for m in conversation if m.role == "tool"}
    for message in reversed(conversation):
        if is_summary(message) or is_fold(message):
            return list(carried)
        for call in reversed(message.tool_calls or []):
            saved = saved_call(call, results)
            if saved is None:
                continue
            try:
                tasks = [item_from_call(t) for t in saved["tasks"]]
                return _with_kept(tasks, str(results[call.id].content))
            except (KeyError, TypeError, ValidationError):
                continue
    return []


async def follow_branch(session: Session, reset: ConversationReset) -> None:
    """After an edit or a sibling switch, show the branch's own list and goal.

    *reset* is the event that will tell the window of it. Without this, the
    next compaction would carry the abandoned branch's plan into a branch that
    never made it, worded as the plan to keep working from, and the Plan pane
    would keep showing it. A summary made before the edit already does: what
    it carries is the plan of the moment it was made.
    """
    # Imported here: they read notes on the log, which cycles back to the session.
    from .branch_goal import branch_goal, logged_plan
    from .plan_review import carry_for

    conversation = session.conversation
    logged = logged_plan(session.event_log.all_events, reset)
    items = branch_task_list(conversation, session.task_list if logged is None else logged[0])
    goal = branch_goal(conversation, logged)
    if items != session.task_list:
        # What the abandoned branch's steps fell short in goes with them.
        session.goal_steps = None
    if items != session.task_list or goal != session.work_goal:
        await set_task_list(session, items, goal)
    at = next((n for n, m in reversed(list(enumerate(conversation))) if is_summary(m)), None)
    if at is not None and logged is not None:
        text = with_carry(content_as_text(conversation[at].content), carry_for(session))
        conversation[at] = replace(conversation[at], content=text)


def restore_task_list(session: Session, events: Sequence[DaemonEvent]) -> None:
    """On revive, the list is the newest ``task_list`` event's."""
    newest = next((e for e in reversed(events) if isinstance(e, TaskList)), None)
    if newest is not None:
        session.task_list = list(newest.items)
        session.work_goal = newest.goal


async def keep_task_list_visible(session: Session) -> None:
    """Log the list again when the log window no longer has it.

    The event log keeps the newest events only, so a long session can
    trim its last ``task_list`` away while the list is still current.
    That event is the list's only copy on disk, so the daemon calls this
    as soon as a rotation drops it: a restart then still finds the list,
    and the next compaction still carries it. An attach calls it too, so
    a window attaching never shows an empty Plan pane. A goal without a list,
    as the app writes it (TD-5524), is kept the same way.
    """
    if not session.task_list and session.work_goal is None:
        return
    if any(isinstance(e, TaskList) for e in session.event_log.all_events):
        return
    await session.event_log.add(
        TaskList(
            session_id=session.id,
            items=list(session.task_list),
            goal=session.work_goal,
            seq=1,
        )
    )
