"""Run a failed turn again (TD-5530).

A turn that failed at the provider leaves its message, and whatever the
agent did before the failure, in the conversation. Trying again is
therefore not a new message: the loop goes on from there. The functions
here are pure; :meth:`tstd.session.Session.retry_turn` uses them.
"""

from __future__ import annotations

from collections.abc import Sequence

from .protocol import ConversationReset, DaemonEvent, TurnComplete, TurnRetried, UserTurn
from .provider import ChatMessage

#: How the assistant text of a failed turn began before TD-5530.
OLD_FAILURE_LINE = "I encountered an error: "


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
