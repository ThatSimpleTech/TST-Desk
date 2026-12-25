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
from .compaction_text import carried, is_fold, is_summary
from .protocol import WorkGoal
from .provider import ChatMessage, content_as_text
from .task_list import goal_from_call, goal_in, saved_call


def branch_goal(conversation: Sequence[ChatMessage]) -> WorkGoal | None:
    """The goal as the branch *conversation* left it, or None when it set none.

    The newest of three records wins: a ``task_list`` call that saved a goal or
    cleared the list, the note on a goal the app wrote, and a summary or a long
    turn's fold, which carry the goal in words.
    """
    results = {m.tool_call_id: m for m in conversation if m.role == "tool"}
    for message in reversed(conversation):
        text = content_as_text(message.content)
        if is_summary(message):
            return goal_in(carried(text))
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
