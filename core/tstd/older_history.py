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

from .chat_history import message_key, reply_mark, turn_owners
from .chat_history_rows import MAX_ROWS, TOTAL_CAP, digest, message_text
from .chat_history_rows import _row as row_of
from .chat_history_rows import _size as row_size
from .compaction_text import is_summary
from .earlier_messages import Earlier, EarlierRow, earlier_key, settled, shaped_row, turn_numbers
from .logging import redact_secrets, redact_structure
from .protocol import DaemonEvent, HistoryMessage, HistoryPart
from .provider import ChatMessage

_BEFORE = re.compile(r"([taz])(\d+)(?:\.(\d+)\.([0-9a-f]{16}))?")
_EARLIER = re.compile(r"s(\d+)")


@dataclass(frozen=True)
class _Entry:
    """One message of the chat: the conversation's, or one that only the file still has."""

    turn: int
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
        found: _Found | None = ([row], None) if row is not None else None
    else:
        found = _older(conversation, earlier, part)
    if found is None:
        return None
    messages, older = found
    answer = HistoryPart(session_id=session_id, part=part, messages=messages, older=older)
    return HistoryPart.model_validate(redact_structure(answer.model_dump()))


_Found = tuple[list[HistoryMessage], str | None]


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


def _older(
    conversation: Sequence[ChatMessage], earlier: Earlier | None, part: str
) -> _Found | None:
    """The messages before the one that *part* names, the newest that fit, and the key of
    those before them."""
    owners = turn_owners(conversation)
    entries = _entries(conversation, owners, earlier)
    end = _place(conversation, owners, entries, earlier, part)
    if end is None and earlier is not None and (seq := _EARLIER.fullmatch(part)) is not None:
        # Turns that nobody can number: the file is all there is to show, as at the start.
        entries = [_Entry(-1, row=row) for row in earlier.rows if row.said]
        end = _of_seq(entries, int(seq.group(1)))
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
            return newest, (
                earlier_key(first.row)
                if first.row is not None
                else message_key(conversation, owners, first.index)
            )
        newest.append(shaped)
        began = at
    newest.reverse()
    return newest, None


def _entries(
    conversation: Sequence[ChatMessage], owners: Sequence[int], earlier: Earlier | None
) -> list[_Entry]:
    """The chat's messages, oldest first. In front of a summary stand those of the turns it
    stands for, from the file."""
    before: dict[int, list[_Entry]] = {}
    rows = [row for row in earlier.rows if row.said] if earlier is not None else []
    for row, turn in zip(rows, turn_numbers(rows, None), strict=True):
        if turn is not None and 0 <= turn < len(owners) and is_summary(conversation[owners[turn]]):
            before.setdefault(owners[turn], []).append(_Entry(turn, row=row))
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
    earlier: Earlier | None,
    part: str,
) -> int | None:
    """How many of *entries* come before the message that *part* names."""
    offset, mark = 0, None
    if (named := _EARLIER.fullmatch(part)) is not None:
        seq = int(named.group(1))
        if (at := _of_seq(entries, seq)) is not None:
            return at
        # The conversation tells of that turn itself, with the steps between.
        rows = [row for row in earlier.rows if row.said] if earlier is not None else []
        turns = zip(rows, turn_numbers(rows, None), strict=True)
        row, turn = next(((r, n) for r, n in turns if r.seq == seq), (None, None))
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
    begins = next((at for at, entry in enumerate(entries) if entry.turn >= turn), len(entries))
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
    # The first entry of a turn is what the user wrote; the reply comes after it.
    return begins + 1 if kind == "a" and own and _asks(conversation, entries[begins]) else begins


def _asks(conversation: Sequence[ChatMessage], entry: _Entry) -> bool:
    if entry.row is not None:
        return entry.row.text is not None
    return conversation[entry.index].role == "user"
