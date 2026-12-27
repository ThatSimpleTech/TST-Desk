"""Run a failed turn again (TD-5530).

A turn that failed at the provider leaves its message, and whatever the
agent did before the failure, in the conversation. Trying again is
therefore not a new message: the loop goes on from there. The functions
here are pure; :meth:`tstd.session.Session.retry_turn` uses them.
"""

from __future__ import annotations

from collections.abc import Sequence

from .protocol import (
    ConversationReset,
    DaemonEvent,
    ToolCall,
    ToolResult,
    TurnComplete,
    TurnRetried,
    UserTurn,
)
from .provider import ChatMessage

#: How the assistant text of a failed turn began before TD-5530.
OLD_FAILURE_LINE = "I encountered an error: "
#: How the id of a command the done-check ran begins (``stop_check.py``).
DONE_CHECK_ID = "check-"


def last_turn_failed(events: Sequence[DaemonEvent]) -> bool:
    """Whether the conversation ends at a turn that failed.

    A turn started since, or a switch to another version of an edited
    message, leaves nothing to try again.
    """
    for event in reversed(events):
        if isinstance(event, TurnComplete):
            return event.failed
        if isinstance(event, UserTurn | TurnRetried | ConversationReset):
            return False
    return False


def last_turn(events: Sequence[DaemonEvent]) -> UserTurn | None:
    """The message that started the last turn, or None when the log no longer has it."""
    for event in reversed(events):
        if isinstance(event, UserTurn) and event.steer is None:
            return event
    return None


def calls_of_last_turn(events: Sequence[DaemonEvent]) -> list[tuple[ToolCall, ToolResult]]:
    """The calls the agent made in the last turn, each with what came back, in that order.

    Not a helper's own calls, nor the done-check's. Ids repeat across replies, so a
    result belongs to the latest call with its id.
    """
    turn = last_turn(events)
    if turn is None:
        return []
    asked: dict[str, ToolCall] = {}
    found: list[tuple[ToolCall, ToolResult]] = []
    for event in events:
        if event.seq < turn.seq or not isinstance(event, ToolCall | ToolResult):
            continue
        if event.worker_id is not None or event.tool_call_id.startswith(DONE_CHECK_ID):
            continue
        if isinstance(event, ToolCall):
            asked[event.tool_call_id] = event
        elif (call := asked.pop(event.tool_call_id, None)) is not None:
            found.append((call, event))
    return found


def ends_in_failure_line(messages: Sequence[ChatMessage]) -> bool:
    """Whether the last message is the error an older version stored as the agent's."""
    if not messages:
        return False
    last = messages[-1]
    return (
        last.role == "assistant"
        and not last.tool_calls
        and isinstance(last.content, str)
        and last.content.startswith(OLD_FAILURE_LINE)
    )
