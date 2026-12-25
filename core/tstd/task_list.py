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
from collections.abc import Mapping, Sequence
from dataclasses import replace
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
}

#: Statuses that still need work (TD-5459). ``blocked`` is closed: the
#: model said why it cannot do the item.
OPEN_STATUSES = frozenset({"pending", "in_progress"})


def render_item(n: int, item: TaskListItem) -> str:
    """One numbered line, its status in brackets, then its check and note."""
    line = f"{n}. [{_LABELS[item.status]}] {item.content}"
    if item.check:
        line += f" | check: {item.check}"
    if item.note:
        line += f" | {'reason' if item.status == 'blocked' else 'note'}: {item.note}"
    return line


def render_tasks(items: Sequence[TaskListItem]) -> str:
    """One numbered line per item, its status in brackets."""
    return "\n".join(render_item(n, item) for n, item in enumerate(items, start=1))


def open_items(items: Sequence[TaskListItem]) -> list[tuple[int, TaskListItem]]:
    """The items still to do, numbered from 1, in list order."""
    return [(n, item) for n, item in enumerate(items, start=1) if item.status in OPEN_STATUSES]


def next_open(items: Sequence[TaskListItem]) -> tuple[int, TaskListItem] | None:
    """The item in progress, else the first pending one."""
    found = open_items(items)
    for n, item in found:
        if item.status == "in_progress":
            return n, item
    return found[0] if found else None


def progress(items: Sequence[TaskListItem]) -> str:
    """``2 of 5 done``, ``all 3 done``, or ``4 of 5 done, 1 blocked``."""
    done = sum(1 for item in items if item.status == "done")
    blocked = sum(1 for item in items if item.status == "blocked")
    if done == len(items):
        return f"all {done} done"
    text = f"{done} of {len(items)} done"
    return f"{text}, {blocked} blocked" if blocked else text


def saved_text(
    items: Sequence[TaskListItem], goal: WorkGoal | None = None, *, changed: bool = False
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
    found = next_open(items)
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
    items: Sequence[TaskListItem], review_round: int = 0, goal: WorkGoal | None = None
) -> str:
    """The list as it rides at the end of every request (TD-5459).

    It follows any trim or fold, so the plan the model wrote is always in
    view, with one line naming the next open item. The goal heads it
    (TD-5466).
    """
    head = f"Your todo list ({progress(items)}"
    head += f", review round {review_round})" if review_round else ")"
    found = next_open(items)
    if found is not None:
        n, item = found
        tail = f"Next open item: {n}. {item.content}"
        if item.check:
            tail += f" (check: {item.check})"
        tail += ". Work it, and keep the list current with task_list."
    else:
        tail = "Every item is done or blocked."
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
    text = (
        f"Your task list as of this summary ({progress(items)}). "
        "Keep working from it; a later task_list call replaces it.\n"
    )
    if goal is not None:
        text += goal_text(goal) + "\n"
    return text + render_tasks(items)


def fold_summary(session: Session) -> str:
    """What a long turn's fold note keeps of the plan (TD-5460).

    The task list as ``carry_text`` writes it, or a line saying there is
    none, so the model knows to write one if work is left.
    """
    carried = carry_text(session.task_list, session.work_goal)
    if session.task_list:
        return carried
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
    tasks: Sequence[dict[str, object]],
    goal: dict[str, object] | None,
    current: WorkGoal | None,
) -> tuple[list[TaskListItem], WorkGoal | None]:
    """The items and the goal a ``task_list`` call saves; raises :class:`ListRefused`.

    Without *goal* the *current* one stays. An empty list clears both.
    """
    try:
        items = [item_from_call(task) for task in tasks]
    except (ValidationError, KeyError, TypeError):
        raise ListRefused("Every task needs some text. Nothing was saved.") from None
    unexplained = [
        n for n, item in enumerate(items, start=1) if item.status == "blocked" and not item.note
    ]
    if unexplained:
        numbers = ", ".join(str(n) for n in unexplained)
        raise ListRefused(
            f"A blocked item needs the reason in note (item {numbers}). Nothing was saved."
        )
    try:
        new_goal = goal_from_call(goal) if goal is not None else current
    except (ValidationError, KeyError, TypeError):
        raise ListRefused(
            "The goal needs all three parts: request, quality and check. Nothing was saved."
        ) from None
    return items, new_goal if items else None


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
    if session.todo_loop is not None:
        session.todo_loop.goal_written()


_SAVED = re.compile(r"Task list (?:saved:.*|cleared\.)")


def saved_line(text: str) -> str:
    """The line of a ``task_list`` result that says the list was saved, else nothing."""
    found = _SAVED.search(text)
    return found.group() if found is not None else ""


def _saved(result: ChatMessage | None) -> bool:
    text = result.content if result is not None else None
    return isinstance(text, str) and saved_line(text) != ""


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

    The newest ``task_list`` call the branch made and saved wins. A branch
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
                return [item_from_call(t) for t in saved["tasks"]]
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
    if items == session.task_list and goal == session.work_goal:
        return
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
