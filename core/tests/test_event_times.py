"""Event times (TD-5457).

The session's event log stamps each event with when it took it, and the time
travels with the event to disk and back, so a window that reopens a chat shows
when each message happened rather than when the chat was opened.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from tstd.protocol import AssistantDelta, UserTurn
from tstd.session import Session
from tstd.session_persist import SessionPersist


async def test_the_log_stamps_each_event_when_it_takes_it(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    before = time.time()
    first = await session.event_log.add(AssistantDelta(session_id=session.id, delta="hi", seq=1))
    second = await session.event_log.add(
        UserTurn(session_id=session.id, turn_id="t1", content="next", seq=1)
    )
    after = time.time()
    assert first.ts is not None and second.ts is not None
    assert before <= first.ts <= second.ts <= after


async def test_an_event_keeps_the_time_it_was_first_logged(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    logged = await session.event_log.add(
        AssistantDelta(session_id=session.id, delta="hi", seq=1, ts=1_797_300_000.0)
    )
    assert logged.ts == 1_797_300_000.0


def test_the_time_survives_a_trip_to_disk(tmp_path: Path) -> None:
    persist = SessionPersist(tmp_path / "data")
    persist.prepare("s1")
    persist.append_event(
        "s1", UserTurn(session_id="s1", turn_id="t1", content="hello", seq=1, ts=1_797_300_000.5)
    )
    loaded = persist.load("s1")
    assert loaded is not None
    assert loaded.events[0].ts == 1_797_300_000.5


def test_an_event_saved_before_times_were_kept_loads_without_one(tmp_path: Path) -> None:
    persist = SessionPersist(tmp_path / "data")
    persist.prepare("s1")
    old = {"type": "user_turn", "seq": 1, "session_id": "s1", "turn_id": "t1", "content": "old"}
    (persist.dir_for("s1") / "events.jsonl").write_text(json.dumps(old) + "\n", encoding="utf-8")
    loaded = persist.load("s1")
    assert loaded is not None
    assert loaded.events[0].ts is None
