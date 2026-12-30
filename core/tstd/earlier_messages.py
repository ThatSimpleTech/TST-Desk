"""What was said in a chat before its event log begins (TD-5574).

The log keeps its newest events only, and a compaction folds the model's copy of the
older turns into a summary. After both, the person's own messages were nowhere. When the
log is shortened, the messages in the part that goes, and the last text of each reply,
are kept in a file of the chat's own; the steps between are not. A window that opens the
chat gets them among the rows of ``conversation_history``, in front of the summary that
stands for their turns.

The text is the log's, redacted when it went in. Pure, apart from the parsing: the file
belongs to ``session_persist``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Literal

from pydantic import BaseModel, Field

from .chat_history import blocked_turns
from .chat_history_rows import TEXT_CAP, TOTAL_CAP, cap, whole_key
from .hooks import HOOK_BLOCKED_NOTE
from .logging import redact_secrets
from .protocol import (
    AssistantDelta,
    AssistantModel,
    AssistantReasoning,
    AssistantRetract,
    ConversationHistory,
    ConversationReset,
    DaemonEvent,
    HistoryMessage,
    ToolCall,
    ToolResult,
    TurnComplete,
    TurnRetried,
    UserTurn,
)


class EarlierPart(BaseModel):
    """What one answer of the model, or a note of the app, said."""

    response_id: str | None = None
    text: str


class EarlierRow(BaseModel):
    """A message of the person (``text``), or the last text of the reply to it (``parts``)."""

    #: The number of its first event.
    seq: int
    text: str | None = None
    #: The user turn's number from the chat's start; None when it is not known, or for a
    #: message a hook blocked, which is no turn.
    turn: int | None = None
    blocked: bool = False
    #: The log hid a value in ``text`` that the model did read, as on ``user_turn`` (TD-5605).
    masked: bool = False
    #: The app began this turn, not the person (TD-5602).
    from_app: bool = False
    parts: list[EarlierPart] = Field(default_factory=list)
    #: A step came after the text, so what the reply says next takes its place.
    over: bool = False

    @property
    def said(self) -> str:
        if self.text is not None:
            return self.text
        return "\n\n".join(t for t in (part.text.strip() for part in self.parts) if t)


class Earlier(BaseModel):
    """The rows, the last event they were made from, and the next user turn's number."""

    last_seq: int = 0
    next_turn: int | None = None
    rows: list[EarlierRow] = Field(default_factory=list)


def settled(earlier: Earlier | None, after: Sequence[DaemonEvent]) -> Earlier | None:
    """*earlier* as the events that came *after* it show it (TD-5605).

    A cut can fall between a message and the note that a hook blocked it, or between
    a reply and its withdrawal. Only what comes next in the same turn says so.
    """
    if earlier is None or not earlier.rows:
        return earlier
    rows = [row.model_copy(deep=True) for row in earlier.rows]
    following = earlier.next_turn
    answered = rows[-1].text is None
    for event in after:
        if event.seq <= earlier.last_seq or getattr(event, "worker_id", None) is not None:
            continue
        if isinstance(event, UserTurn | ConversationReset | TurnComplete):
            break
        if isinstance(event, AssistantRetract):
            _withdraw(rows, event.response_id)
        if answered or not isinstance(
            event, AssistantDelta | AssistantReasoning | ToolCall | ToolResult
        ):
            continue
        answered = True
        last = rows[-1]
        if (
            isinstance(event, AssistantDelta)
            and event.delta.startswith(HOOK_BLOCKED_NOTE)
            and not last.blocked
        ):
            if following is not None and last.turn is not None:
                following -= 1
            last.blocked, last.turn = True, None
    return earlier.model_copy(update={"rows": rows, "next_turn": following})


def turns_before(earlier: Earlier | None, events: Sequence[DaemonEvent]) -> int | None:
    """How many turns the chat had before *events*, its log; None when nobody knows.

    The rows end where the log begins, unless a stop came between the two writes. Then
    some of the turns are in both, and only without an edit among them can they be told.
    """
    if earlier is None or earlier.next_turn is None or not events:
        return None
    both = [event for event in events if event.seq <= earlier.last_seq]
    if any(isinstance(event, ConversationReset) for event in both):
        return None
    turns = len([row for row in earlier.rows if row.seq >= events[0].seq and row.turn is not None])
    return earlier.next_turn - turns


def add_events(earlier: Earlier | None, dropped: Sequence[DaemonEvent]) -> Earlier:
    """*earlier* with what *dropped*, the events the log lets go of, say."""
    earlier = settled(earlier, dropped)
    if earlier is None:
        # Numbered only when they are the chat's first: an older version threw such
        # events away, and a turn given a wrong number would stand in a wrong place.
        starts = bool(dropped) and dropped[0].seq == 1
        earlier = Earlier(next_turn=0 if starts else None)
    # Seen already when the log could not be rewritten the last time.
    events = [event for event in dropped if event.seq > earlier.last_seq]
    rows = [row.model_copy(deep=True) for row in earlier.rows]
    following = earlier.next_turn
    blocked = blocked_turns(events)
    for at, event in enumerate(events):
        if isinstance(event, UserTurn):
            stopped = at in blocked
            rows.append(
                EarlierRow(
                    seq=event.seq,
                    text=event.content,
                    turn=None if stopped else following,
                    blocked=stopped,
                    masked=bool(event.masked),
                    from_app=event.from_app,
                )
            )
            if following is not None and not stopped:
                following += 1
        elif isinstance(event, ConversationReset):
            following = _reset(rows, event, following)
        elif isinstance(event, AssistantDelta):
            _say(rows, event)
        elif isinstance(event, AssistantRetract):
            _withdraw(rows, event.response_id)
        elif (
            (isinstance(event, ToolCall) and event.worker_id is None)
            or isinstance(event, TurnRetried)
            # A corrected report: what comes takes its place (TD-5607).
            or (isinstance(event, AssistantModel) and event.corrects)
        ):
            if rows and rows[-1].text is None:
                rows[-1].over = True
    last = events[-1].seq if events else earlier.last_seq
    return Earlier(last_seq=last, next_turn=following, rows=rows)


def _reset(rows: list[EarlierRow], event: ConversationReset, following: int | None) -> int | None:
    """A message was edited, or another version of it chosen: what follows it is gone
    from the chat, as in the window. The next turn's number."""
    if following is not None:
        for at, row in enumerate(rows):
            if row.turn is not None and row.turn >= event.user_index:
                del rows[at:]
                break
    if event.user_turns is None:
        return event.user_index  # its own user_turn follows
    rows.append(EarlierRow(seq=event.seq, text=event.content, turn=event.user_index))
    return event.user_turns


def _say(rows: list[EarlierRow], event: AssistantDelta) -> None:
    last = rows[-1] if rows else None
    if last is None or last.text is not None:
        rows.append(EarlierRow(seq=event.seq))
    elif last.over:
        rows[-1] = EarlierRow(seq=event.seq)
    parts = rows[-1].parts
    if parts and parts[-1].response_id == event.response_id:
        parts[-1].text += event.delta
    else:
        parts.append(EarlierPart(response_id=event.response_id, text=event.delta))


def _withdraw(rows: list[EarlierRow], response_id: str) -> None:
    if rows and rows[-1].text is None:
        rows[-1].parts = [p for p in rows[-1].parts if p.response_id != response_id]


def with_earlier(
    history: ConversationHistory, earlier: Earlier | None, window: Sequence[DaemonEvent]
) -> ConversationHistory:
    """*history* with the messages the saved conversation no longer holds.

    They have no ``user_index``: the conversation holds no such turn to fork. Without a
    numbering (``user_turns`` None) they are all there is to show from before the window.
    What does not fit is asked for with ``older`` (TD-5597).
    """
    joined = _joined(history, earlier, window)
    return joined if joined.truncated else joined.model_copy(update={"older": None})


def _joined(
    history: ConversationHistory, earlier: Earlier | None, window: Sequence[DaemonEvent]
) -> ConversationHistory:
    earlier = settled(earlier, window)
    if earlier is None:
        return history
    begins = window[0].seq if window else earlier.last_seq + 1
    rows = [row for row in earlier.rows if row.seq < begins and row.said]
    if not rows:
        return history
    if history.user_turns is None:
        messages, cut = _shaped(rows, TOTAL_CAP)
        older = earlier_key(rows[-len(messages)]) if cut and messages else None
        cut = cut or rows[0].turn != 0
        return history.model_copy(update={"messages": messages, "truncated": cut, "older": older})
    turns = turn_numbers(rows, history.user_turns if earlier.last_seq + 1 == begins else None)
    return _among(history, history.user_turns, rows, turns)


def turn_numbers(rows: Sequence[EarlierRow], turns_before: int | None) -> list[int | None]:
    """The turn each row belongs to. Unnumbered rows that reach up to the window are
    counted from *turns_before*, the turns before it, back."""
    numbers: list[int | None] = [row.turn for row in rows]
    if turns_before is not None and all(number is None for number in numbers):
        left = turns_before
        for at in range(len(rows) - 1, -1, -1):
            if rows[at].text is not None and not rows[at].blocked:
                left -= 1
                numbers[at] = left
    # A reply, and a message a hook blocked, stand with the message before them.
    turn: int | None = None
    for at, number in enumerate(numbers):
        if number is None and turn is None:
            first = next((n for n in numbers[at:] if n is not None), None)
            turn = None if first is None else first - 1
        turn = turn if number is None else number
        numbers[at] = turn
    return numbers


def _among(
    history: ConversationHistory,
    turns_before: int,
    rows: Sequence[EarlierRow],
    turns: Sequence[int | None],
) -> ConversationHistory:
    """*rows* put where their turns belong: before the summary that stands for them, and
    in front of a history cut at its start. Once some do not fit, nothing older goes in
    front of those that do: then what is missing is all in one place (TD-5597)."""
    messages = history.messages
    summed = 0
    begins = turns_before
    for message in messages:
        if message.user_index is not None:
            begins = message.user_index
            break
        summed += message.folded_turns
    begins -= summed  # the first turn the history's own messages tell of

    #: Where in the history each row goes in front of.
    places: dict[int, list[EarlierRow]] = {}
    for row, turn in zip(rows, turns, strict=True):
        if turn is None:
            continue
        place = 0 if turn < begins else _summary_of(messages, begins, turn)
        # The history begins with the end of this turn: only the question is missing.
        if turn == begins - 1 and _begins_with_reply(messages) and row.text is None:
            continue
        if place is not None:
            places.setdefault(place, []).append(row)
    if not places:
        return history
    room = TOTAL_CAP - sum(len(message.text) for message in messages)
    merged: list[HistoryMessage] = []
    cut = False
    older = history.older
    for at in range(len(messages), -1, -1):
        here = places.get(at, [])
        shaped, cut = _shaped(here, room)
        room -= sum(len(message.text) for message in shaped)
        merged = [*shaped, *messages[at : at + 1], *merged]
        if shaped:
            older = earlier_key(here[-len(shaped)])
        elif cut and at:
            older = f"z{_turns_to(messages, begins, at)}"
        if cut:
            break
    whole = turns[0] == 0 and not cut
    return history.model_copy(
        update={
            "messages": merged,
            "truncated": cut or (history.truncated and not whole),
            "older": older,
        }
    )


def earlier_key(row: EarlierRow) -> str:
    """What the part of the chat before *row* is asked for with."""
    return f"s{row.seq}"


def _turns_to(messages: Sequence[HistoryMessage], begins: int, at: int) -> int:
    """The last turn that the summary at *at* stands for."""
    following = begins
    for message in messages[: at + 1]:
        if message.user_index is not None:
            following = message.user_index + 1
        following += message.folded_turns
    return following - 1


def _begins_with_reply(messages: Sequence[HistoryMessage]) -> bool:
    return bool(messages) and messages[0].role == "assistant"


def _summary_of(messages: Sequence[HistoryMessage], begins: int, turn: int) -> int | None:
    """The place of the summary that stands for *turn*; None when no summary does."""
    following = begins
    for at, message in enumerate(messages):
        if message.role == "summary":
            if following <= turn < following + message.folded_turns:
                return at
            following += message.folded_turns
        elif message.user_index is not None:
            following = message.user_index + 1
    return None


def _shaped(rows: Iterable[EarlierRow], room: int) -> tuple[list[HistoryMessage], bool]:
    """The newest of *rows* that fit in *room* characters, and whether others did not."""
    shaped: list[HistoryMessage] = []
    for row in reversed(list(rows)):
        message = shaped_row(row)
        if len(message.text) > room:
            shaped.reverse()
            return shaped, True
        room -= len(message.text)
        shaped.append(message)
    shaped.reverse()
    return shaped, False


def shaped_row(row: EarlierRow) -> HistoryMessage:
    """*row* as the window gets it."""
    said = row.said
    role: Literal["user", "assistant"] = "assistant" if row.text is None else "user"
    whole = whole_key(said, redact_secrets(said))
    return HistoryMessage(
        role=role,
        text=cap(said, TEXT_CAP),
        masked=row.masked or None,
        whole=whole,
        from_app=row.from_app,
    )
