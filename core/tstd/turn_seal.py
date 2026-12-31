"""Seal a turn a restart or a crash cut in half (TD-5018, TD-5507).

A daemon that dies mid-turn leaves a log whose last ``user_turn`` has no
``turn_complete`` after it, and often a conversation whose last
assistant message asked for tools that never answered. Revived as is,
the window shows a turn that never ends, and the next request carries
tool calls with no tool reply, which providers refuse. The functions
here are pure: the caller decides when to ask and what to do with the
answer.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from .protocol import (
    CostUpdate,
    DaemonEvent,
    SessionState,
    TurnComplete,
    TurnRetried,
    UserTurn,
    VerifyResult,
    VerifyStarted,
)
from .provider import ChatMessage, ToolCall

if TYPE_CHECKING:
    from .router import TierName

# The tool reply a cut call gets. It says what is known and nothing more: the
# call may have partly run, and a command outlives an engine that crashed.
CUT_BY_RESTART = (
    "Not finished: TST Desk restarted during this call. It may have partly run, or still "
    "be running; check before running it again."
)
# The same for a call whose loop raised, in a daemon that goes on (TD-5605).
CUT_BY_CRASH = (
    "Not finished: something in TST Desk failed during this call. It may have partly run; "
    "check before running it again."
)
#: Its code on the ``tool_result``.
CUT_CODE = "cut_by_restart"
# And one that the restart came before, in a turn that goes on (TD-5587).
NOT_BEGUN = (
    "Not run: TST Desk restarted before this call began. "
    "See what the restart left, then make the call again if it still fits."
)
NOT_BEGUN_CODE = "not_begun"
INTERRUPTED_BY_RESTART = "interrupted_by_restart"
# The reason a clean stop gives each loop it ends (TD-5018). Like a revive's
# ``running``, it is the daemon's lifecycle, not use of the chat: neither
# moves the row's ``updated_at`` (TD-5201).
SHUTDOWN_REASON = "daemon shutdown"
# The loop itself raised, so it never reported the turn it was in (TD-5507).
LOOP_CRASHED = "loop_crashed"
# The reason of a loop whose task was cancelled and its session was not.
TASK_CANCELLED = "task cancelled"
# The result a review a restart cut off gets (TD-5158).
REVIEW_CUT_BY_RESTART = "Not reviewed: TST Desk restarted during the review."


#: Events that only a running turn writes.
_IN_A_TURN = frozenset(
    {"assistant_delta", "assistant_reasoning", "tool_call", "tool_result", "shell_output"}
)


def ends_by_cancel(state: object, reason: object) -> bool:
    """Whether a ``session_state`` ended the chat's turn: it was cancelled (TD-5606).

    A cancelled turn gets no ``turn_complete``. Not when the app's own end
    cancelled the loop: that turn was cut off.
    """
    return state == "cancelled" and reason not in (SHUTDOWN_REASON, TASK_CANCELLED)


def began_before(rows: Sequence[tuple[int, str]]) -> bool:
    """Whether a log that names no turn's start or end begins inside a turn (TD-5569).

    A log keeps its newest events, so one long turn pushes its own start out
    of it. What the turn wrote is still there, and no ``turn_complete`` after
    it: the turn never ended. *rows* are the log's (seq, type), oldest first.
    """
    return bool(rows) and rows[0][0] > 1 and any(kind in _IN_A_TURN for _, kind in rows)


def open_turn(events: Sequence[DaemonEvent]) -> bool:
    """True when the last turn to start has no ``turn_complete`` and no cancel after it."""
    last_user = 0
    last_end = 0
    for event in events:
        if isinstance(event, UserTurn | TurnRetried):
            last_user = max(last_user, event.seq)
        elif isinstance(event, TurnComplete) or (
            isinstance(event, SessionState) and ends_by_cancel(event.state, event.reason)
        ):
            last_end = max(last_end, event.seq)
    if not last_user and not last_end:
        return began_before([(event.seq, event.type) for event in events])
    return last_user > last_end


def crashed_turn(
    events: Sequence[DaemonEvent], *, session_id: str, tier: TierName, now: float
) -> TurnComplete | None:
    """The ``turn_complete`` of a turn whose loop raised, or ``None`` (TD-5507).

    Alerts and the scheduler learn that a turn failed from this event, and a
    loop that raised never wrote it. ``None`` when the turn already ended in
    a failure: one failed turn is one alert. The cost is the last one the
    turn reported; its tokens are only in the audit database.
    """
    cost = 0.0
    started = now
    for event in reversed(events):
        if isinstance(event, TurnComplete):
            if event.failed:
                return None
            break
        if isinstance(event, TurnRetried) or (isinstance(event, UserTurn) and event.steer is None):
            started = event.ts or now
            break
        if isinstance(event, CostUpdate) and cost == 0.0:
            cost = event.turn_cost
    return TurnComplete(
        session_id=session_id,
        tokens=0,
        cost=cost,
        tier=tier,
        duration=max(0.0, now - started),
        failed=True,
        error_code=LOOP_CRASHED,
        seq=1,
    )


def open_review(events: Sequence[DaemonEvent]) -> bool:
    """True when the last ``verify_started`` has no finished ``verify_result`` after it.

    A pending ``verify_result`` is an ask-mode card, which nothing runs.
    """
    started = 0
    finished = 0
    for event in events:
        if isinstance(event, VerifyStarted):
            started = max(started, event.seq)
        elif isinstance(event, VerifyResult) and not event.pending:
            finished = max(finished, event.seq)
    return started > finished


def cut_calls(messages: Sequence[ChatMessage]) -> list[ToolCall]:
    """The tool calls the trailing assistant message left without a reply."""
    index = len(messages) - 1
    while index >= 0 and messages[index].role == "tool":
        index -= 1
    if index < 0 or messages[index].role != "assistant":
        return []
    answered = {message.tool_call_id for message in messages[index + 1 :]}
    return [call for call in messages[index].tool_calls or [] if call.id not in answered]


def repair_cut_conversation(
    messages: Sequence[ChatMessage], reply: str = CUT_BY_RESTART
) -> list[ChatMessage]:
    """*messages* with *reply* for every tool call that was left open.

    Mostly the last assistant message was cut. A loop that raised left one
    further up, with a helper's note or the person's next message behind it
    (TD-5605). Tool replies that did land stay where they are, and the missing
    ones follow them in call order. A conversation with nothing open comes
    back unchanged.
    """
    whole: list[ChatMessage] = []
    waiting: list[ToolCall] = []

    def close() -> None:
        whole.extend(
            ChatMessage(role="tool", content=reply, tool_call_id=call.id) for call in waiting
        )
        waiting.clear()

    for message in messages:
        if message.role == "tool":
            waiting[:] = [call for call in waiting if call.id != message.tool_call_id]
        else:
            close()
            waiting.extend(message.tool_calls or [] if message.role == "assistant" else [])
        whole.append(message)
    close()
    return whole
