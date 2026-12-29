"""The parts of an old chat that its first frame had no room for (TD-5597).

A window that opens a chat gets its newest messages in one ``conversation_history``, capped
so that a chat of megabytes still opens at once. What was left out is asked for with
``load_history``: the messages right before the first one the window has, or the whole text
of one that was cut. The frame gives the key for each, and this finds the place again.

A key names a message by what does not move: its turn's number in the chat, and what it says.
The chat may have gone on since, its log may have let go of more, a summary may stand for
those turns now. Then the messages come from the chat's file of earlier messages instead, as
they do in the first frame (:mod:`tstd.earlier_messages`).

``t4``
    Before turn 4.
``a4.17.1f0c...``
    Before the message in turn 4's reply that says that; there it is the 17th after the
    turn's first.
``z4``
    Before the summary that stands for turn 4.
``s901``
    Before the message of the file whose first event has that number.
``w1f0c...``
    The whole text of the message that says that.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from .chat_history import history_before_window, message_key, reply_mark, turn_owners
from .chat_history_rows import MAX_ROWS, TOTAL_CAP, digest, message_text
from .chat_history_rows import _row as row_of
from .chat_history_rows import _size as row_size
from .compaction_text import is_summary
from .earlier_messages import Earlier, EarlierRow, earlier_key, settled, shaped_row, turn_numbers
from .logging import redact_secrets, redact_structure
from .protocol import ConversationHistory, DaemonEvent, HistoryMessage, HistoryPart
from .provider import ChatMessage

_BEFORE = re.compile(r"([taz])(\d+)(?:\.(\d+)\.([0-9a-f]{16}))?")
_EARLIER = re.compile(r"s(\d+)")


@dataclass(frozen=True)
class _Entry:
    """One message of the chat: the conversation's, or one that only the file still has."""

    turn: int | None
    index: int = -1
    row: EarlierRow | None = None


def history_part(
    session_id: str,
    conversation: Sequence[ChatMessage],
    earlier: Earlier | None,
    window: Sequence[DaemonEvent],
    part: str,
) -> HistoryPart | None:
    """What the key *part* asks for, scrubbed as the first frame is; None when the chat has
    nothing that it can mean. *window* is the log. Pure: a long conversation is read off the
    event loop."""
    earlier = settled(earlier, window)
    if part.startswith("w"):
        row = _whole(conversation, earlier, part[1:])
        found: _Found | None = ([row], None, False) if row is not None else None
    else:
        known = _numbered(conversation, earlier, window)
        found = _older(conversation, known, part)
    if found is None:
        return None
    messages, older, truncated = found
    answer = HistoryPart(
        session_id=session_id, part=part, messages=messages, older=older, truncated=truncated
    )
    return HistoryPart.model_validate(redact_structure(answer.model_dump()))


def offered(
    history: ConversationHistory,
    conversation: Sequence[ChatMessage],
    earlier: Earlier | None,
    window: Sequence[DaemonEvent],
) -> ConversationHistory:
    """The first frame, with ``older`` only when there is something to ask for: what an older
    version threw away is gone."""
    if history.older is None:
        return history
    known = _numbered(conversation, settled(earlier, window), window)
    _, end = _before(conversation, turn_owners(conversation), known, history.older)
    if end:
        return history
    return history.model_copy(update={"older": None})


#: The messages, the key of what comes before them, and whether something did.
_Found = tuple[list[HistoryMessage], str | None, bool]
#: The file's messages, each with its turn's number, as far as somebody can number it.
_Known = Sequence[tuple[EarlierRow, int | None]]


def _numbered(
    conversation: Sequence[ChatMessage],
    earlier: Earlier | None,
    window: Sequence[DaemonEvent],
) -> _Known:
    if earlier is None:
        return ()
    rows = [row for row in earlier.rows if row.said]
    before = None
    if earlier.next_turn is None and window and earlier.last_seq + 1 == window[0].seq:
        # Counted back from the log, as for the first frame.
        before = history_before_window("", conversation, window).user_turns
    return list(zip(rows, turn_numbers(rows, before), strict=True))


def _whole(
    conversation: Sequence[ChatMessage], earlier: Earlier | None, wanted: str
) -> HistoryMessage | None:
    owners = turn_owners(conversation)
    turn_of = {owner: turn for turn, owner in enumerate(owners)}
    for index, message in enumerate(conversation):
        text = message_text(message) if index or message.role != "system" else ""
        if text and digest(text) == wanted:
            row = row_of(message, index, turn_of, owners, len(owners))
            if row is not None:
                return row.model_copy(update={"text": redact_secrets(text), "whole": None})
    for old in earlier.rows if earlier is not None else ():
        if digest(old.said) == wanted:
            row = shaped_row(old)
            return row.model_copy(update={"text": redact_secrets(old.said), "whole": None})
    return None


def _before(
    conversation: Sequence[ChatMessage], owners: Sequence[int], known: _Known, part: str
) -> tuple[list[_Entry], int | None]:
    """The chat's messages, and how many of them come before the one that *part* names; None
    when it names none."""
    entries = _entries(conversation, owners, known)
    end = _place(conversation, owners, entries, known, part)
    if end is None and (seq := _EARLIER.fullmatch(part)) is not None:
        # Turns that nobody can number: the file is all there is to show, as at the start.
        entries = [_Entry(turn, row=row) for row, turn in known]
        end = _of_seq(entries, int(seq.group(1)))
    return entries, end


def _older(conversation: Sequence[ChatMessage], known: _Known, part: str) -> _Found | None:
    """The messages before the one that *part* names, the newest that fit, and the key of
    those before them."""
    owners = turn_owners(conversation)
    entries, end = _before(conversation, owners, known, part)
    if end is None:
        return None
    turn_of = {owner: turn for turn, owner in enumerate(owners)}
    newest: list[HistoryMessage] = []
    room = TOTAL_CAP
    began = end
    for at in range(end - 1, -1, -1):
        entry = entries[at]
        if entry.row is not None:
            shaped: HistoryMessage | None = shaped_row(entry.row)
        else:
            message = conversation[entry.index]
            shaped = row_of(message, entry.index, turn_of, owners, len(owners))
        if shaped is None:
            continue
        room -= row_size(shaped)
        if newest and (room < 0 or len(newest) == MAX_ROWS):
            first = entries[began]
            newest.reverse()
            key = (
                earlier_key(first.row)
                if first.row is not None
                else message_key(conversation, owners, first.index)
            )
            return newest, key, True
        newest.append(shaped)
        began = at
    newest.reverse()
    # The file begins where an older version still threw messages away.
    starts = entries[0] if entries else None
    lost = (
        starts is not None and starts.row is not None and (starts.turn is None or starts.turn > 0)
    )
    return newest, None, lost


def _entries(
    conversation: Sequence[ChatMessage], owners: Sequence[int], known: _Known
) -> list[_Entry]:
    """The chat's messages, oldest first. In front of a summary stand those of the turns it
    stands for, from the file."""
    before: dict[int, list[_Entry]] = {}
    for row, turn in known:
        # A first message that a hook blocked has no turn before it.
        at = max(turn, 0) if turn is not None else len(owners)
        if at < len(owners) and is_summary(conversation[owners[at]]):
            before.setdefault(owners[at], []).append(_Entry(at, row=row))
    last_of = {owner: turn for turn, owner in enumerate(owners)}
    entries: list[_Entry] = []
    at_turn = -1
    for index, message in enumerate(conversation):
        at_turn = last_of.get(index, at_turn)
        if index > 0 or message.role != "system":
            entries += [*before.get(index, []), _Entry(at_turn, index)]
    return entries


def _of_seq(entries: Sequence[_Entry], seq: int) -> int | None:
    return next(
        (at for at, e in enumerate(entries) if e.row is not None and e.row.seq == seq), None
    )


def _place(
    conversation: Sequence[ChatMessage],
    owners: Sequence[int],
    entries: Sequence[_Entry],
    known: _Known,
    part: str,
) -> int | None:
    """How many of *entries* come before the message that *part* names."""
    offset, mark = 0, None
    if (named := _EARLIER.fullmatch(part)) is not None:
        seq = int(named.group(1))
        if (at := _of_seq(entries, seq)) is not None:
            return at
        # The conversation tells of that turn itself, with the steps between.
        row, turn = next(((r, n) for r, n in known if r.seq == seq), (None, None))
        if row is None or turn is None:
            return None
        kind = "a" if row.text is None else "t"
    elif (key := _BEFORE.fullmatch(part)) is not None:
        kind, turn, mark = key.group(1), int(key.group(2)), key.group(4)
        offset = int(key.group(3) or 0)
    else:
        return None
    if turn > len(owners):
        return None
    begins = next(
        (at for at, entry in enumerate(entries) if entry.turn is not None and entry.turn >= turn),
        len(entries),
    )
    own = [at for at in range(begins, len(entries)) if entries[at].turn == turn]
    if kind == "z":
        return next((at for at in own if entries[at].row is None), begins)
    if mark is not None:
        said = [
            at
            for at in own
            if entries[at].row is None
            and digest(reply_mark(conversation[entries[at].index])) == mark
        ]
        if said:
            wanted = owners[turn] + offset
            return min(said, key=lambda at: abs(entries[at].index - wanted))
    if kind == "t" or not own:
        return begins
    # What the user wrote comes first in a turn, then the reply.
    return next((at for at in own if not _asks(conversation, entries[at])), own[-1] + 1)


def _asks(conversation: Sequence[ChatMessage], entry: _Entry) -> bool:
    if entry.row is not None:
        return entry.row.text is not None
    return conversation[entry.index].role == "user"
