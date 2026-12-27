"""The goal of the branch a chat is on (TD-5524).

An edited message or another version of it changes the conversation. The goal
follows it, as the task list does: it stays only when the conversation that is
left set it. Otherwise a menu asked for in a message that is gone would stay the
goal of the packing list that took its place.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import ValidationError

from .app_goal import noted_goal
from .branch_log import branch_events
from .compaction_text import carried, is_fold, is_summary
from .protocol import (
    ConversationReset,
    DaemonEvent,
    TaskList,
    TaskListItem,
    TurnComplete,
    UserTurn,
    WorkGoal,
)
from .provider import ChatMessage, content_as_text
from .task_list import goal_from_call, goal_in, saved_call

#: The to-do list and the goal at one point of a chat.
Plan = tuple[Sequence[TaskListItem], WorkGoal | None]


def logged_plan(events: Sequence[DaemonEvent], reset: ConversationReset) -> Plan | None:
    """The plan of the branch *reset* leaves the chat on, as the log has it.

    None when the log lost its start and nothing left in it says. A list logged
    after a turn's end is not that turn's: it was set for the branch the person
    went to from there.
    """
    newest: TaskList | None = None
    ended = False
    for event in branch_events([*events, reset]):
        if isinstance(event, UserTurn | TurnComplete):
            ended = isinstance(event, TurnComplete)
        elif isinstance(event, TaskList) and not ended:
            newest = event
    if newest is not None:
        return newest.items, newest.goal
    return ([], None) if events and events[0].seq == 1 else None


def branch_goal(conversation: Sequence[ChatMessage], logged: Plan | None = None) -> WorkGoal | None:
    """The goal as the branch *conversation* left it, or None when it set none.

    The newest of three records wins: a ``task_list`` call that saved a goal or
    cleared the list, the note on a goal the app wrote, and a summary or a long
    turn's fold, which carry the goal in words. A summary carries the goal of
    the moment it was made, which may be that of a message edited since, so
    what the log says comes before it.
    """
    results = {m.tool_call_id: m for m in conversation if m.role == "tool"}
    for message in reversed(conversation):
        text = content_as_text(message.content)
        if is_summary(message):
            return goal_in(carried(text)) if logged is None else logged[1]
        if is_fold(message):
            return goal_in(text)
        # A note is a message of the app's own, or the end of a tool's result.
        noted = noted_goal(text) if message.check or message.role == "tool" else None
        if noted is not None:
            return noted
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
