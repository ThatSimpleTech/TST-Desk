"""The model's memory of a chat, built anew from the chat's log (TD-5574).

A chat whose ``conversation.json`` is damaged or gone could be read and never
continued, though its log still has the messages. This makes them into messages again:
what the person and the model said, the calls, and their results as the window shows
them. Pictures and thinking are not in the log, and what was redacted there stays so.
Messages the log has let go of come from the file kept of them (``earlier_messages``).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from .branch_log import counted_branch
from .chat_history_rows import typed_text
from .earlier_messages import Earlier, EarlierRow, settled, turns_before
from .protocol import (
    AssistantDelta,
    AssistantModel,
    AssistantReasoning,
    AssistantRetract,
    ConversationReset,
    DaemonEvent,
    ToolCall,
    ToolResult,
    TurnComplete,
    UserTurn,
)
from .provider import ChatMessage, FunctionCall
from .provider import ToolCall as WireCall
from .turn_wait import NOTE_PREFIX

#: Every call needs a reply, and the log has none for this one.
NO_RESULT = "The result of this call is not in the chat's log."


class _Step:
    """One reply of the model: its text, its calls and their results."""

    def __init__(self) -> None:
        #: The response, the text, and whether that is for the app (TD-5607).
        self.parts: list[tuple[str | None, str, bool]] = []
        self.corrects = False
        self.calls: list[ToolCall] = []
        self.results: dict[str, str] = {}

    def messages(self) -> list[ChatMessage]:
        text = "".join(part for _, part, _ in self.parts)
        if not text.strip() and not self.calls:
            return []
        calls = [
            WireCall(
                id=call.tool_call_id,
                function=FunctionCall(name=call.name, arguments=json.dumps(call.arguments)),
            )
            for call in self.calls
        ]
        shown = "".join(part for _, part, for_app in self.parts if not for_app)
        said = ChatMessage(
            role="assistant",
            content=text or None,
            tool_calls=calls or None,
            shown=None if shown == text else shown,
            corrects=self.corrects,
        )
        return [
            said,
            *(
                ChatMessage(
                    role="tool",
                    content=self.results.get(call.id, NO_RESULT),
                    tool_call_id=call.id,
                )
                for call in calls
            ),
        ]


@dataclass(frozen=True)
class Rebuilt:
    """The messages, and whether some from before an edit are missing (TD-5605): the turns of
    a log that lost its beginning in an older version have no numbers, so nobody can say
    which of them the edit left standing."""

    messages: list[ChatMessage]
    gaps: bool = False


def rebuilt_conversation(
    events: Sequence[DaemonEvent], earlier: Earlier | None
) -> list[ChatMessage]:
    """The messages of the branch the chat is on; none when the log has none of the person's."""
    return rebuilt(events, earlier).messages


def rebuilt(events: Sequence[DaemonEvent], earlier: Earlier | None) -> Rebuilt:
    """``rebuilt_conversation``, and what is known to be missing."""
    earlier = settled(earlier, events)
    messages = _before(events, earlier)
    branch, gaps = counted_branch(events, turns_before(earlier, events))
    step = _Step()
    open_turn = False
    for event in branch:
        if isinstance(event, UserTurn):
            messages += step.messages()
            step = _Step()
            steer = open_turn and event.steer is not None
            words = f"{NOTE_PREFIX} {event.content}" if event.from_app else event.content
            messages.append(ChatMessage(role="user", content=words, steer=steer))
            open_turn = True
        elif isinstance(event, AssistantDelta) or (
            isinstance(event, AssistantReasoning) and event.for_app
        ):
            if step.calls:
                messages += step.messages()
                step = _Step()
            for_app = isinstance(event, AssistantReasoning)
            step.parts.append((event.response_id, event.delta, for_app))
        elif isinstance(event, AssistantModel) and event.corrects:
            step = _corrected(step, event.response_id, messages)
        elif isinstance(event, AssistantRetract):
            step.parts = [part for part in step.parts if part[0] != event.response_id]
            step.corrects = step.corrects and bool(step.parts)
        elif isinstance(event, ToolCall):
            if step.calls and len(step.results) >= len(step.calls):
                messages += step.messages()
                step = _Step()
            step.calls.append(event)
        elif isinstance(event, ToolResult):
            if any(call.tool_call_id == event.tool_call_id for call in step.calls):
                step.results[event.tool_call_id] = event.output
        elif isinstance(event, TurnComplete):
            messages += step.messages()
            step = _Step()
            open_turn = False
    messages += step.messages()
    if not any(message.role == "user" for message in messages):
        return Rebuilt([])
    return Rebuilt(messages, gaps)


def _corrected(step: _Step, response_id: str, messages: list[ChatMessage]) -> _Step:
    """The step of a corrected report, which is a message of its own (TD-5607); what *step*
    held before it goes to *messages*."""
    own = [part for part in step.parts if part[0] == response_id]
    step.parts = [part for part in step.parts if part[0] != response_id]
    messages += step.messages()
    new = _Step()
    new.parts, new.corrects = own, True
    return new


def _before(events: Sequence[DaemonEvent], earlier: Earlier | None) -> list[ChatMessage]:
    """What was said before the log's first event."""
    if earlier is None:
        return []
    begins = events[0].seq if events else earlier.last_seq + 1
    rows: list[EarlierRow] = []
    kept_from_model = False  # a message a hook blocked, and the note that answers it
    for row in earlier.rows:
        kept_from_model = row.blocked if row.text is not None else kept_from_model
        if row.seq < begins and row.said and not kept_from_model:
            rows.append(row)
    resets = [event.user_index for event in events if isinstance(event, ConversationReset)]
    if resets:
        # An edit of a turn that is no longer in the log: what followed it is not this branch's.
        edited = min(resets)
        at = next((i for i, r in enumerate(rows) if r.turn is not None and r.turn >= edited), None)
        rows = rows if at is None else rows[:at]
    return [
        ChatMessage(role="assistant", content=row.said)
        if row.text is None
        else ChatMessage(role="user", content=typed_text(row.text))
        for row in rows
    ]
