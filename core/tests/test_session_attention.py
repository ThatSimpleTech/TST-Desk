"""Chats that wait for the person, failed or were cut off carry a mark (TD-5523).

The window keeps these on top of its list, so the engine has to say which
they are: also right after a restart, before anybody opened a chat, and to a
window that is looking at another chat when it happens.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import loopback_serve, recv_until, window
from tstd.daemon import Daemon
from tstd.protocol import AssistantDelta, SessionGoal, TurnComplete, TurnOutcome, UserTurn
from tstd.session_persist import SessionPersist
from tstd.session_store import SessionStore


@asynccontextmanager
async def _running(data: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Daemon]:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    daemon = Daemon(data_dir=data)
    task = asyncio.create_task(daemon.run())
    try:
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        yield daemon
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


async def _chat(daemon: Daemon, work: Path) -> str:
    raw = await daemon._start_session(str(work))
    assert raw is not None
    return str(json.loads(raw)["session_id"])


async def _ask(daemon: Daemon, sid: str, text: str = "do it") -> None:
    session = daemon.session_registry.get(sid)
    assert session is not None
    await session.event_log.add(UserTurn(session_id=sid, turn_id=f"t-{text}", content=text, seq=1))


async def _end(
    daemon: Daemon, sid: str, *, code: str | None = None, outcome: TurnOutcome | None = None
) -> None:
    session = daemon.session_registry.get(sid)
    assert session is not None
    await session.event_log.add(
        TurnComplete(
            session_id=sid,
            tokens=0,
            cost=0.0,
            tier="brain",
            duration=0.0,
            failed=code is not None,
            error_code=code,
            outcome=outcome,
            seq=1,
        )
    )


async def _marks(daemon: Daemon) -> dict[str, str | None]:
    rows = json.loads(await daemon._handle_list_sessions())["sessions"]
    return {row["session_id"]: row["attention"] for row in rows}


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    return folder


async def test_one_of_each_is_marked_after_a_restart_with_30_newer_chats(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "d"
    async with _running(data, monkeypatch) as daemon:
        waiting, failed, cut, fine = [await _chat(daemon, work) for _ in range(4)]
        await _ask(daemon, waiting)
        parked = daemon.session_registry.get(waiting)
        assert parked is not None
        await parked.set_state("awaiting_approval", reason="a question")
        await _ask(daemon, failed)
        await _end(daemon, failed, code="server_error")
        await _ask(daemon, cut)
        await _ask(daemon, fine)
        await _end(daemon, fine)
        newer = [await _chat(daemon, work) for _ in range(30)]
        before = await _marks(daemon)
        assert before[waiting] == "waiting"
        assert before[failed] == "failed"
        # Its turn runs, so nothing is cut off yet.
        assert before[cut] is None and before[fine] is None

    async with _running(data, monkeypatch) as daemon:
        assert all(daemon.session_registry.get(sid) is None for sid in before)
        after = await _marks(daemon)
        assert after[failed] == "failed"
        assert after[cut] == "cut_off"
        # Its question went with the old process: the turn stopped there.
        assert after[waiting] == "cut_off"
        assert after[fine] is None
        assert [after[sid] for sid in newer] == [None] * 30


async def test_a_turn_longer_than_the_tail_still_reads_as_cut_off(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "d"
    async with _running(data, monkeypatch) as daemon:
        cut, fine = await _chat(daemon, work), await _chat(daemon, work)
        for sid in (cut, fine):
            await _ask(daemon, sid)
            if sid == fine:
                await _end(daemon, sid)
            session = daemon.session_registry.get(sid)
            assert session is not None
            for _ in range(5):
                # Text that names the event types is only text.
                await session.event_log.add(
                    AssistantDelta(
                        session_id=sid, delta='{"type":"turn_complete"}' + "x" * 40_000, seq=1
                    )
                )

    read: list[str] = []
    real = __import__("tstd.session_persist", fromlist=["SessionPersist"]).SessionPersist.load

    def counting(self: object, session_id: str) -> object:
        read.append(session_id)
        return real(self, session_id)

    async with _running(data, monkeypatch) as daemon:
        read.clear()
        monkeypatch.setattr("tstd.session_persist.SessionPersist.load", counting)
        marks = await _marks(daemon)
        assert marks[cut] == "cut_off" and marks[fine] is None
        assert read == [], "listing reads no whole log"


async def test_a_turn_that_pushed_its_own_start_out_of_the_log_is_cut_off(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-5569: the log keeps its newest events, and a long turn writes more than that."""
    data = tmp_path / "d"
    async with _running(data, monkeypatch) as daemon:
        daemon._session_persist = SessionPersist(data, log_max_events=20)
        cut, fine, quiet = [await _chat(daemon, work) for _ in range(3)]
        for sid in (cut, fine, quiet):
            await _ask(daemon, sid)
            session = daemon.session_registry.get(sid)
            assert session is not None
            for n in range(60):
                await session.event_log.add(
                    AssistantDelta(session_id=sid, delta=f"w{n} " + "x" * 9_000, seq=1)
                )
            if sid != cut:
                await _end(daemon, sid)
        # Then 60 events that are no turn's: a finished chat stays finished.
        done = daemon.session_registry.get(quiet)
        assert done is not None
        for n in range(60):
            await done.event_log.add(
                SessionGoal(session_id=quiet, goal=f"g{n}", change="set", seq=1)
            )
    for sid in (cut, quiet):
        kinds = {event.type for event in SessionPersist(data).load(sid).events}
        assert not kinds & {"user_turn", "turn_complete"}, "the start is out of the log"

    async with _running(data, monkeypatch) as daemon:
        marks = await _marks(daemon)
        assert (marks[cut], marks[fine], marks[quiet]) == ("cut_off", None, None)
        features = ["machines", "replay_done"]
        async with window(daemon, features) as ws:
            await ws.send(json.dumps({"type": "attach", "session_id": cut, "from_seq": 1}))
            ended = await recv_until(ws, lambda f: f["type"] in ("turn_complete", "replay_done"))
            assert ended.get("error_code") == "interrupted_by_restart", ended


async def test_opening_the_chat_clears_the_mark_for_good(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "d"
    async with _running(data, monkeypatch) as daemon:
        failed, cut = await _chat(daemon, work), await _chat(daemon, work)
        await _ask(daemon, failed)
        await _end(daemon, failed, code="auth_error")
        await _ask(daemon, cut)

    features = ["machines", "replay_done"]
    async with _running(data, monkeypatch) as daemon, window(daemon, features) as ws:
        for sid in (failed, cut):
            # A window picking up where its connection broke opens nothing.
            await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 3}))
            await recv_until(
                ws, lambda f, sid=sid: f["type"] == "replay_done" and f["session_id"] == sid
            )
        assert await _marks(daemon) == {failed: "failed", cut: "cut_off"}
        for sid in (failed, cut):
            await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
        await recv_until(ws, lambda f: _listed(f) == {failed: None, cut: None})

    async with _running(data, monkeypatch) as daemon:
        assert await _marks(daemon) == {failed: None, cut: None}


async def _endings(daemon: Daemon) -> dict[str, str | None]:
    rows = json.loads(await daemon._handle_list_sessions())["sessions"]
    return {row["session_id"]: row["ended"] for row in rows}


async def test_an_opened_chat_still_says_how_its_last_turn_ended(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-5522: opening it takes the mark away, and the row must not say Done."""
    data = tmp_path / "d"
    async with _running(data, monkeypatch) as daemon:
        failed, needs, stopped, fine, cut = [await _chat(daemon, work) for _ in range(5)]
        for sid in (failed, needs, stopped, fine, cut):
            await _ask(daemon, sid)
        await _end(daemon, failed, code="server_error")
        await _end(daemon, needs, outcome="needs_you")
        await _end(daemon, stopped, code="stopped")
        await _end(daemon, fine, outcome="checked")

    said = {failed: "failed", needs: "needs_you", stopped: "stopped", fine: None, cut: "cut_off"}
    async with _running(data, monkeypatch) as daemon, window(daemon, ["replay_done"]) as ws:
        assert await _endings(daemon) == said
        for sid in said:
            await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
            await recv_until(
                ws, lambda f, sid=sid: f["type"] == "replay_done" and f["session_id"] == sid
            )
        assert await _marks(daemon) == dict.fromkeys(said)
        assert await _endings(daemon) == said

    async with _running(data, monkeypatch) as daemon:
        assert await _endings(daemon) == said, "also after a restart"


async def test_the_next_turn_replaces_how_the_last_one_ended(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _running(tmp_path / "d", monkeypatch) as daemon:
        sid = await _chat(daemon, work)
        await _ask(daemon, sid)
        await _end(daemon, sid, code="rate_limited")
        assert await _endings(daemon) == {sid: "failed"}
        await _ask(daemon, sid, "again")
        assert await _endings(daemon) == {sid: None}
        await _end(daemon, sid)
        assert await _endings(daemon) == {sid: None}


async def test_the_next_turn_replaces_the_mark(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _running(tmp_path / "d", monkeypatch) as daemon:
        sid = await _chat(daemon, work)
        await _ask(daemon, sid)
        await _end(daemon, sid, code="rate_limited")
        assert await _marks(daemon) == {sid: "failed"}
        await _ask(daemon, sid, "again")
        assert await _marks(daemon) == {sid: None}
        await _end(daemon, sid)
        assert await _marks(daemon) == {sid: None}


def _listed(frame: dict[str, Any]) -> dict[str, str | None] | None:
    if frame["type"] != "session_list":
        return None
    return {row["session_id"]: row["attention"] for row in frame["sessions"]}


async def test_a_window_on_another_chat_is_told(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _running(tmp_path / "d", monkeypatch) as daemon:
        asks, fails = await _chat(daemon, work), await _chat(daemon, work)
        async with window(daemon, ["machines"]) as ws:
            await _ask(daemon, asks)
            session = daemon.session_registry.get(asks)
            assert session is not None
            await session.set_state("awaiting_approval", reason="a question")
            await recv_until(ws, lambda f: _listed(f) == {asks: "waiting", fails: None})
            await _ask(daemon, fails)
            await _end(daemon, fails, code="server_error")
            await recv_until(ws, lambda f: _listed(f) == {asks: "waiting", fails: "failed"})
            await session.set_state("running", reason="answered")
            await recv_until(ws, lambda f: _listed(f) == {asks: None, fails: "failed"})


async def test_a_job_that_needs_the_person_is_marked_and_a_finished_one_is_not(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-5521: it ended without a failure, and still waits for somebody."""
    data = tmp_path / "d"
    async with _running(data, monkeypatch) as daemon:
        needs, checked, unchecked = [await _chat(daemon, work) for _ in range(3)]
        await _ask(daemon, needs)
        await _end(daemon, needs, outcome="needs_you")
        await _ask(daemon, checked)
        await _end(daemon, checked, outcome="checked")
        await _ask(daemon, unchecked)
        await _end(daemon, unchecked, outcome="unchecked")
        assert await _marks(daemon) == {needs: "needs_you", checked: None, unchecked: None}
    async with _running(data, monkeypatch) as daemon:
        assert (await _marks(daemon))[needs] == "needs_you"


async def test_a_store_without_the_field_loads_and_a_refresh_keeps_the_mark(
    tmp_path: Path,
) -> None:
    store = SessionStore(tmp_path)
    await store.upsert("s1", str(tmp_path), "running")
    assert await store.set_attention("s1", "failed") is True
    assert await store.set_attention("s1", "failed") is False
    await store.upsert("s1", str(tmp_path), "running")
    path = tmp_path / "sessions.json"
    record = SessionStore(tmp_path).get("s1")
    assert record is not None and record.attention == "failed"
    path.write_text(path.read_text().replace('"attention"', '"from_another_build"'))
    old = SessionStore(tmp_path).get("s1")
    assert old is not None and old.attention is None
