"""A finished turn's streamed chunks, stored as one event per run (PERF2-08, CHAT-03).

The daemon logs one ``assistant_delta`` (or ``assistant_reasoning``) per
provider chunk, about one token. A long reply was thousands of events, so
reopening its chat re-rendered the reply once per stored chunk (a 50,000-token
answer took 11 minutes), and the 10,000-event cap counted tokens: four long
replies pushed a chat's first turns out of its log.

When a turn completes, each run of consecutive chunks of one kind and one
response becomes a single event carrying the joined text and the run's last
seq. The in-memory log keeps where each original seq started in the joined
text, so a window that reattaches partway through a run is sent exactly the
text it missed (``slice_from``).
"""

from __future__ import annotations

from dataclasses import dataclass

from .protocol import AssistantDelta, AssistantReasoning, DaemonEvent, TurnComplete

_CHUNKS = (AssistantDelta, AssistantReasoning)


@dataclass(frozen=True)
class Run:
    """One merged run: its last seq, and each original seq's start offset."""

    last_seq: int
    starts: tuple[tuple[int, int], ...]


def _joins(left: DaemonEvent, right: DaemonEvent) -> bool:
    if type(left) is not type(right) or not isinstance(left, _CHUNKS):
        return False
    assert isinstance(right, _CHUNKS)
    return left.session_id == right.session_id and left.response_id == right.response_id


def _turn_start(events: list[DaemonEvent]) -> int:
    """Index just after the turn before the last one ended."""
    for i in range(len(events) - 2, -1, -1):
        if isinstance(events[i], TurnComplete):
            return i + 1
    return 0


def coalesce_last_turn(events: list[DaemonEvent]) -> tuple[list[DaemonEvent], list[Run]]:
    """*events* with the last turn's chunk runs merged, and the runs merged.

    The list must end with that turn's ``turn_complete``. Runs of one chunk
    are left as they are, and nothing before the turn is touched.
    """
    start = _turn_start(events)
    out = events[:start]
    runs: list[Run] = []
    i = start
    while i < len(events):
        j = i + 1
        while j < len(events) and _joins(events[j - 1], events[j]):
            j += 1
        if j - i < 2:
            out.append(events[i])
        else:
            merged, run = _merge(events[i:j])
            out.append(merged)
            runs.append(run)
        i = j
    return out, runs


def _merge(chunks: list[DaemonEvent]) -> tuple[DaemonEvent, Run]:
    starts: list[tuple[int, int]] = []
    parts: list[str] = []
    offset = 0
    for chunk in chunks:
        assert isinstance(chunk, _CHUNKS)
        starts.append((chunk.seq, offset))
        parts.append(chunk.delta)
        offset += len(chunk.delta)
    last = chunks[-1]
    merged = last.model_copy(update={"delta": "".join(parts)})
    return merged, Run(last_seq=last.seq, starts=tuple(starts))


def slice_from(event: DaemonEvent, run: Run, seq: int) -> DaemonEvent:
    """*event* (a merged run) holding only the text from original seq *seq* on."""
    assert isinstance(event, _CHUNKS)
    offset = next((start for original, start in run.starts if original >= seq), None)
    if offset is None or offset == 0:
        return event
    return event.model_copy(update={"delta": event.delta[offset:]})
