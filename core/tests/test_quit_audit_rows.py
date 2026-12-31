"""TD-5574: a quit right after an answer keeps the audit log's last rows.

Two rows could go missing: the turn's own, when the quit ended the chat's loop while
the turn's end was still being written elsewhere (2 of 100 recorded runs), and the
last model call's, the question what to remember (1 of 74, when a quit still asked it).
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

from tests.machine_helpers import Fleet, ask, eventually, recv_until, window
from tstd.audit import AuditStore
from tstd.audit_writer import AuditWriter
from tstd.mock import MockProvider, Script
from tstd.protocol import DaemonEvent, TurnComplete
from tstd.session import Session, SessionEventLog


def _count(path: Path, table: str) -> int:
    db = sqlite3.connect(path)
    try:
        return int(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        db.close()


async def test_a_turn_whose_end_is_cut_off_has_its_row(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    begun = asyncio.Event()

    async def slow_disk(event: DaemonEvent, log: SessionEventLog) -> None:
        begun.set()
        await asyncio.Event().wait()

    session.event_log.subscribe(slow_disk)
    writer = AuditWriter(AuditStore(tmp_path / "audit.db"))
    writer.start()
    writer.attach_session(session)
    end = TurnComplete(session_id=session.id, tokens=7, cost=0.0, tier="brain", duration=1.0, seq=1)
    telling = asyncio.create_task(session.event_log.add(end))
    await begun.wait()
    telling.cancel()  # the quit ends the chat's loop
    with pytest.raises(asyncio.CancelledError):
        await telling
    await writer.close()
    assert _count(tmp_path / "audit.db", "turns") == 1


async def test_the_audit_log_joining_in_the_middle_tells_nobody_twice(tmp_path: Path) -> None:
    """A chat's first event stood twice in its file: the audit log came in while the disk
    was still being told of it."""
    session = Session(str(tmp_path))
    begun, go_on, saved = asyncio.Event(), asyncio.Event(), list[int]()

    async def disk(event: DaemonEvent, log: SessionEventLog) -> None:
        saved.append(event.seq)
        begun.set()
        await go_on.wait()

    session.event_log.subscribe(disk)
    end = TurnComplete(session_id=session.id, tokens=7, cost=0.0, tier="brain", duration=1.0, seq=1)
    telling = asyncio.create_task(session.event_log.add(end))
    await begun.wait()
    writer = AuditWriter(AuditStore(tmp_path / "audit.db"))
    writer.attach_session(session)
    go_on.set()
    await telling
    await writer.close()
    assert saved == [1]


@pytest.mark.parametrize(("quiet", "asked"), [(1800.0, 1), (0.0, 2)])
async def test_every_model_call_before_the_quit_has_its_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quiet: float, asked: int
) -> None:
    """The quit itself asks for nothing (TD-5581). What to remember of a chat is asked when
    it has been quiet for a while, and the quit may come right after that."""
    monkeypatch.setattr("tstd.daemon.MEMORY_QUIET_SECONDS", quiet)
    fleet = Fleet(monkeypatch)
    provider = MockProvider(default=Script(kind="stream", content="[]"))
    daemon = await fleet.start(tmp_path / "d", provider=provider)
    (work := tmp_path / "ws").mkdir()
    async with window(daemon) as ws:
        opened = await ask(ws, {"type": "open_workspace", "path": str(work)}, "session_state")
        sid = opened["session_id"]
        await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
        await ws.send(json.dumps({"type": "user_message", "session_id": sid, "content": "hi"}))
        await recv_until(ws, lambda f: f["type"] == "turn_complete")
        await eventually(lambda: len(provider.calls) == asked, 10)
    await fleet.stop(daemon)
    assert len(provider.calls) == asked
    assert _count(tmp_path / "d" / "audit.db", "model_calls") == asked
    assert _count(tmp_path / "d" / "audit.db", "turns") == 1
