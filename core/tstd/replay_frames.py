"""An attach's replay in a few messages instead of thousands (TD-5578).

The log keeps every piece of an answer as an event of its own, up to 10,000 of
them, and a replay sent a frame for each: half a second of the engine's time, in
which no other chat got on. A client that asks for ``replay_events`` gets the
same events many to a message. Pieces of one text that follow each other are one
event with the whole text; the log itself keeps them as they are, so an older
version reads it as before.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence

from .protocol import AssistantDelta, AssistantReasoning, DaemonEvent, ShellOutput

#: Where a message or a joined text ends, in characters: some 5 ms of the
#: engine's time to build and pack, after which the other chats have their turn.
PART_CHARS = 128 * 1024


def replay_parts(
    session_id: str, events: Sequence[DaemonEvent], known: int | None = None
) -> Iterator[tuple[str, int]]:
    """The ``replay_events`` messages for *events* (in seq order), and the last
    seq each stands for. Built one at a time, as they are asked for.

    *known* is the last seq this connection was sent before. No text is joined
    across it: a client that read that far takes what comes after it and no
    more.
    """
    texts: list[str] = []
    size = first = last = at = 0
    while at < len(events):
        start = events[at]
        if texts and (size >= PART_CHARS or start.seq != last + 1):
            yield _part(session_id, first, last, texts), last
            texts, size = [], 0
        if not texts:
            first = start.seq
        event, at = _next(events, at, known)
        text = event.model_dump_json()
        texts.append(text)
        size += len(text)
        last = event.seq
    if texts:
        yield _part(session_id, first, last, texts), last


def _part(session_id: str, first: int, last: int, texts: list[str]) -> str:
    """A ``ReplayEvents`` as its model writes it, from events already written."""
    return (
        f'{{"type":"replay_events","seq":{last},"session_id":{json.dumps(session_id)},'
        f'"first_seq":{first},"events":[{",".join(texts)}]}}'
    )


def _next(events: Sequence[DaemonEvent], at: int, known: int | None) -> tuple[DaemonEvent, int]:
    """The event at *at*, with the pieces that go on with its text, and where the next is."""
    start = events[at]
    of, text = _piece(start)
    texts, size, end = [text], len(text), at + 1
    while (
        of is not None
        and end < len(events)
        and size < PART_CHARS
        and events[end].seq == events[end - 1].seq + 1
        and events[end - 1].seq != known
    ):
        which, text = _piece(events[end])
        if which != of:
            break
        texts.append(text)
        size += len(text)
        end += 1
    if end == at + 1:
        return start, end
    field = "chunk" if isinstance(start, ShellOutput) else "delta"
    joined = {field: "".join(texts), "seq": events[end - 1].seq}
    return start.model_copy(update=joined), end


def _piece(event: DaemonEvent) -> tuple[tuple[object, ...] | None, str]:
    """Which text *event* is a piece of, None when it is no piece of one, and the piece.

    One from before events had a time (``ts``) is not joined to one that has it.
    """
    if isinstance(event, AssistantDelta | AssistantReasoning):
        for_app = isinstance(event, AssistantReasoning) and event.for_app
        return (event.type, event.response_id, event.ts is None, for_app), event.delta
    if isinstance(event, ShellOutput):
        return (event.type, event.tool_call_id, event.stream, event.ts is None), event.chunk
    return None, ""
