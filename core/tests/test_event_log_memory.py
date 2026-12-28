"""A chat's log holds what its events have in common once (TD-5572)."""

from __future__ import annotations

import json

from tstd.protocol import AssistantDelta, DaemonEvent, parse_daemon_event
from tstd.session import SessionEventLog

CHAT = "2d38e7d1-c712-4044-a48b-22c52767a1d4"


def _read(seq: int, text: str) -> AssistantDelta:
    """A chunk as it is read from the chat's file: every string its own."""
    row = {"type": "assistant_delta", "session_id": CHAT, "seq": seq, "ts": 1.5}
    event = parse_daemon_event(json.dumps({**row, "response_id": "answer-1", "delta": text}))
    assert isinstance(event, AssistantDelta)
    return event


def _common(one: DaemonEvent, two: DaemonEvent) -> list[bool]:
    assert isinstance(one, AssistantDelta) and isinstance(two, AssistantDelta)
    return [
        one.model_fields_set is two.model_fields_set,
        one.session_id is two.session_id,
        one.response_id is two.response_id,
    ]


def test_events_read_from_disk_share_what_they_repeat() -> None:
    first, second = _read(1, "one"), _read(2, "two")
    assert _common(first, second) == [False, False, False]
    before = [first.model_dump_json(), second.model_dump_json()]
    log = SessionEventLog()
    log.replace([first, second])
    assert _common(*log.all_events) == [True, True, True]
    assert [event.model_dump_json() for event in log.all_events] == before


async def test_so_do_new_ones() -> None:
    log = SessionEventLog()
    for text in ("one ", "two "):
        await log.add(
            AssistantDelta(session_id="".join(CHAT), seq=1, response_id="answer-1", delta=text)
        )
    first, second = log.all_events
    assert _common(first, second) == [True, True, True]
    assert (first.seq, second.seq) == (1, 2)


async def test_one_event_can_change_without_the_others() -> None:
    log = SessionEventLog()
    log.replace([_read(1, "one"), _read(2, "two")])
    first, second = log.all_events
    copy = first.model_copy(update={"delta": "another", "seq": 9})
    assert isinstance(first, AssistantDelta)
    first.delta = "changed"
    assert isinstance(second, AssistantDelta)
    assert (first.delta, second.delta, copy.seq) == ("changed", "two", 9)
    assert second.model_dump(exclude_unset=True).keys() == {
        *("type", "session_id", "seq", "ts", "response_id", "delta")
    }
