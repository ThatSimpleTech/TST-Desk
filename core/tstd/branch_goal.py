"""The goal of the branch a chat is on (TD-5524).

An edited message or another version of it changes the conversation. The goal
follows it, as the task list does: it stays only when the conversation that is
left set it. Otherwise a menu asked for in a message that is gone would stay the
goal of the packing list that took its place.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import ValidationError

from .app_goal import APP_WROTE
from .compaction_text import is_fold, is_summary
from .protocol import DaemonEvent, TaskList, TodoLoop, WorkGoal
from .provider import ChatMessage, content_as_text
from .task_list import goal_from_call, goal_text, saved_call


def branch_goal(
    conversation: Sequence[ChatMessage], current: WorkGoal | None, events: Sequence[DaemonEvent]
) -> WorkGoal | None:
    """The goal as the branch *conversation* left it, or None when it set none.

    The newest of three records wins: a ``task_list`` call that saved a goal or
    cleared the list, the note on a goal the app wrote, and a summary, which
    carries the goal in words. The last two are matched with the goals this chat
    has had: *current*, and those *events* still hold.
    """
    known = _known(current, events)
    results = {m.tool_call_id: m for m in conversation if m.role == "tool"}
    for message in reversed(conversation):
        text = content_as_text(message.content)
        summary = is_summary(message) or is_fold(message)
        for goal in known:
            if (goal_text(goal) if summary else APP_WROTE.format(goal=goal)) in text:
                return goal
        if summary:
            return None
        for call in reversed(message.tool_calls or []):
            saved = saved_call(call, results)
            if saved is None:
                continue
            if saved.get("tasks") == []:
                return None
            if saved.get("goal") is None:
                continue  # it left the goal as it was
            try:
                return goal_from_call(saved["goal"])
            except (KeyError, TypeError, ValidationError):
                continue
    return None


def _known(current: WorkGoal | None, events: Sequence[DaemonEvent]) -> list[WorkGoal]:
    """The goals this chat has had, the newest first."""
    goals = [current] if current is not None else []
    for event in reversed(events):
        goal = event.goal if isinstance(event, (TaskList, TodoLoop)) else None
        if goal is not None and goal not in goals:
            goals.append(goal)
    return goals
