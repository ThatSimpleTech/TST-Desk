"""The daemon listens before it revives a single chat (the 0.5.4 start-up fix).

A long-used install (183 chats) failed to start in 0.5.4 and 0.5.5: every
chat was revived, each one walking its folder for the trust card, before
port.json was written, and the host gave up after 30 seconds. Now the port
opens first, and a chat is revived when it is first used (PERF-02, the
audit of 0.5.10). Only a chat a crash cut off mid-work is revived in the
background, so the list does not keep saying it runs.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.machine_helpers import ask, loopback_serve, window
from tstd.daemon import Daemon
from tstd.port_file import port_file_path


async def _seed(data: Path, work: Path, n: int) -> list[str]:
    daemon = Daemon(data_dir=data)
    ids = []
    for _ in range(n):
        raw = await daemon._start_session(str(work))
        assert raw is not None
        ids.append(str(json.loads(raw)["session_id"]))
    await daemon._shutdown()
    return ids


async def test_the_port_opens_before_any_chat_is_revived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "ws"
    work.mkdir()
    data = tmp_path / "d"
    ids = await _seed(data, work, 3)

    gate = asyncio.Event()
    real = Daemon._restore_record

    async def slow(self: Daemon, record: object) -> None:
        await gate.wait()  # a revive that would take for ever
        await real(self, record)  # type: ignore[arg-type]

    monkeypatch.setattr(Daemon, "_restore_record", slow)
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    daemon = Daemon(data_dir=data)
    task = asyncio.create_task(daemon.run())
    try:
        for _ in range(200):
            if port_file_path(data).exists():
                break
            await asyncio.sleep(0.02)
        assert port_file_path(data).exists(), "port.json waited for revive"
        assert daemon.session_registry.get(ids[0]) is None  # nothing revived yet
        gate.set()
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        # PERF-02: nothing is revived until it is used; then only that chat.
        assert all(daemon.session_registry.get(i) is None for i in ids)
        await daemon._ensure_restored(ids[0])
        assert daemon.session_registry.get(ids[0]) is not None
        assert daemon.session_registry.get(ids[1]) is None
    finally:
        daemon._shutdown_event.set()
        gate.set()
        await asyncio.wait_for(task, 10)


async def test_a_chat_used_first_is_revived_first_and_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "ws"
    work.mkdir()
    data = tmp_path / "d"
    ids = await _seed(data, work, 3)
    wanted = ids[0]

    others = asyncio.Event()
    real = Daemon._restore_record

    async def hold_the_rest(self: Daemon, record: object) -> None:
        if getattr(record, "session_id", None) != wanted:
            await others.wait()
        await real(self, record)  # type: ignore[arg-type]

    monkeypatch.setattr(Daemon, "_restore_record", hold_the_rest)
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    daemon = Daemon(data_dir=data)
    task = asyncio.create_task(daemon.run())
    try:
        for _ in range(200):
            if daemon.ws_server.port > 0:
                break
            await asyncio.sleep(0.02)
        async with window(daemon) as ws:
            state = await asyncio.wait_for(
                ask(ws, {"type": "attach", "session_id": wanted, "from_seq": 1}), 5
            )
        assert state.get("session_id") == wanted
        assert daemon.session_registry.get(wanted) is not None
        assert daemon.session_registry.get(ids[1]) is None  # the rest still wait
    finally:
        others.set()
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


async def test_the_scheduler_starts_once_parked_chats_are_back_not_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # PERF-02: the scheduler waited for every chat (34 s at 400 chats).
    from tstd.scheduler.models import Job
    from tstd.scheduler.store import get_job, save_job

    work = tmp_path / "ws"
    work.mkdir()
    data = tmp_path / "d"
    ids = await _seed(data, work, 3)
    parked = ids[1]
    save_job(
        data,
        Job.model_validate(
            {
                "id": "inbox",
                "workspace": str(work),
                "instruction": "summarize the inbox",
                "cadence": "every 1 hour",
                "next_run": "2099-01-01T00:00:00+00:00",
                "deliver_to": "window",
                "parked_session_id": parked,
                "parked_started_at": "2026-11-28T00:00:00+00:00",
            }
        ),
    )
    gate = asyncio.Event()
    real = Daemon._restore_record
    revived: list[str] = []

    async def slow(self: Daemon, record: object) -> None:
        sid = record.session_id  # type: ignore[attr-defined]
        if sid != parked:
            await gate.wait()  # every other chat's revive takes for ever
        await real(self, record)  # type: ignore[arg-type]
        revived.append(sid)

    monkeypatch.setattr(Daemon, "_restore_record", slow)
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    daemon = Daemon(data_dir=data)
    task = asyncio.create_task(daemon.run())
    try:
        for _ in range(250):
            job = get_job(data, "inbox")
            if job is not None and job.parked_session_id is None:
                break
            await asyncio.sleep(0.02)
        job = get_job(data, "inbox")
        assert job is not None and job.parked_session_id is None, "the park was not closed"
        assert revived == [parked], "only the parked chat was revived"
    finally:
        daemon._shutdown_event.set()
        gate.set()
        await asyncio.wait_for(task, 10)


async def test_a_parked_chat_that_cannot_be_revived_does_not_stop_the_scheduler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review of the PERF-02 change: the revive step sat outside every try.
    from tstd.scheduler.models import Job
    from tstd.scheduler.store import get_job, save_job

    work = tmp_path / "ws"
    work.mkdir()
    data = tmp_path / "d"
    ids = await _seed(data, work, 2)
    save_job(
        data,
        Job.model_validate(
            {
                "id": "inbox",
                "workspace": str(work),
                "instruction": "summarize the inbox",
                "cadence": "every 1 hour",
                "next_run": "2099-01-01T00:00:00+00:00",
                "deliver_to": "window",
                "parked_session_id": ids[0],
                "parked_started_at": "2026-11-28T00:00:00+00:00",
            }
        ),
    )
    real = Daemon._restore_record

    async def broken(self: Daemon, record: object) -> None:
        if record.session_id == ids[0]:  # type: ignore[attr-defined]
            raise RuntimeError("snapshot unreadable")
        await real(self, record)  # type: ignore[arg-type]

    monkeypatch.setattr(Daemon, "_restore_record", broken)
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    daemon = Daemon(data_dir=data)
    task = asyncio.create_task(daemon.run())
    try:
        for _ in range(250):
            job = get_job(data, "inbox")
            if job is not None and job.parked_session_id is None:
                break
            await asyncio.sleep(0.02)
        job = get_job(data, "inbox")
        assert job is not None and job.parked_session_id is None, "the scheduler went on"
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


async def test_a_chat_the_background_is_reviving_is_waited_for_not_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Off the waiting list but not registered yet: an attach in that gap was
    # answered session_not_found (found by the attach-history tests).
    work = tmp_path / "ws"
    work.mkdir()
    data = tmp_path / "d"
    (wanted,) = await _seed(data, work, 1)
    started, release = asyncio.Event(), asyncio.Event()
    real = Daemon._restore_record

    async def slow(self: Daemon, record: object) -> None:
        started.set()
        await release.wait()  # the background revive is mid-way through it
        await real(self, record)  # type: ignore[arg-type]

    monkeypatch.setattr(Daemon, "_restore_record", slow)
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    daemon = Daemon(data_dir=data)
    task = asyncio.create_task(daemon.run())
    first: asyncio.Task[None] | None = None
    try:
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        # A first use (here the scheduler's) is mid-way through reviving it.
        first = asyncio.create_task(daemon._ensure_restored(wanted))
        await asyncio.wait_for(started.wait(), 5)
        assert wanted not in daemon._restore_pending
        async with window(daemon) as ws:
            asked = asyncio.create_task(
                ask(ws, {"type": "attach", "session_id": wanted, "from_seq": 1})
            )
            await asyncio.sleep(0.2)
            assert not asked.done(), "it waits for the revive in progress"
            release.set()
            state = await asyncio.wait_for(asked, 5)
        assert state.get("type") != "error" and state.get("session_id") == wanted
    finally:
        release.set()
        if first is not None:
            await asyncio.gather(first, return_exceptions=True)
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


async def test_one_chat_that_cannot_be_revived_does_not_stop_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "ws"
    work.mkdir()
    data = tmp_path / "d"
    ids = await _seed(data, work, 3)
    real = Daemon._restore_record
    broken = ids[1]

    async def one_breaks(self: Daemon, record: object) -> None:
        if getattr(record, "session_id", None) == broken:
            raise RuntimeError("snapshot unreadable")
        await real(self, record)  # type: ignore[arg-type]

    monkeypatch.setattr(Daemon, "_restore_record", one_breaks)
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    daemon = Daemon(data_dir=data)
    task = asyncio.create_task(daemon.run())
    try:
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        await daemon._restore_sessions()  # revive every chat, as a test or tool may
        assert daemon.session_registry.get(broken) is None
        assert all(daemon.session_registry.get(i) is not None for i in ids if i != broken)
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


async def test_search_catches_up_a_chat_without_reviving_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # PERF-02: what a chat logged but never indexed (a crash mid-reply) is
    # indexed at start; the chat itself waits until it is used.
    from tstd.protocol import AssistantDelta, TurnComplete, UserTurn
    from tstd.session_persist import SessionPersist

    work = tmp_path / "ws"
    work.mkdir()
    data = tmp_path / "d"
    (sid,) = await _seed(data, work, 1)
    persist = SessionPersist(data, log_max_events=10_000)
    for seq, event in enumerate(
        (
            UserTurn(session_id=sid, turn_id="t9", content="walrus migration", seq=1),
            AssistantDelta(session_id=sid, delta="the walrus plan", seq=1),
            TurnComplete(session_id=sid, tokens=1, cost=0.0, tier="brain", duration=0.1, seq=1),
        ),
        start=1000,
    ):
        persist.append_event(sid, event.model_copy(update={"seq": seq}))
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    daemon = Daemon(data_dir=data)
    task = asyncio.create_task(daemon.run())
    try:
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        assert daemon.session_registry.get(sid) is None, "not revived"
        seen = await asyncio.to_thread(daemon._session_index.indexed_seq, sid)
        assert seen is not None and seen >= 1002, "indexed up to the last logged event"
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


async def test_a_waiting_chat_lists_as_a_revive_would_show_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review of TD-5400: after a clean quit a chat is stored cancelled; until
    # first used it listed as cancelled with no events, which broke
    # `tst run --continue`, `--session` and the window's choice of chat.
    from tstd.session_store import SessionStore

    work = tmp_path / "ws"
    work.mkdir()
    data = tmp_path / "d"
    (sid,) = await _seed(data, work, 1)
    store = SessionStore(data)
    await store.update_state(sid, "cancelled", touch=False)
    await store._persist()
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    daemon = Daemon(data_dir=data)
    task = asyncio.create_task(daemon.run())
    try:
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        rows = json.loads(await daemon._handle_list_sessions())["sessions"]
        (row,) = [r for r in rows if r["session_id"] == sid]
        last = daemon._session_persist.tail(sid)
        assert last is not None
        assert row["state"] == "running" and row["event_count"] == last.last_seq > 0
        assert daemon.session_registry.get(sid) is None, "still not revived"
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


async def test_a_log_ending_in_state_events_is_not_read_at_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review of TD-5400: the index commits a seq only for text, so a log
    # ending in state events looked behind and was read whole every start.
    work = tmp_path / "ws"
    work.mkdir()
    data = tmp_path / "d"
    await _seed(data, work, 2)
    loads: list[str] = []
    real = __import__("tstd.session_persist", fromlist=["SessionPersist"]).SessionPersist.load

    def counting(self: object, session_id: str) -> object:
        loads.append(session_id)
        return real(self, session_id)

    monkeypatch.setattr("tstd.session_persist.SessionPersist.load", counting)
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    daemon = Daemon(data_dir=data)
    task = asyncio.create_task(daemon.run())
    try:
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        assert loads == [], "no log was read whole"
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


async def test_a_list_before_the_survey_shows_rows_as_a_revive_would(tmp_path: Path) -> None:
    # Review of TD-5400: before the start survey reached a chat, it listed
    # with its stored state; `tst run` lists right after the port opens.
    from tstd.session_store import SessionStore

    work = tmp_path / "ws"
    work.mkdir()
    data = tmp_path / "d"
    (sid,) = await _seed(data, work, 1)
    store = SessionStore(data)
    await store.update_state(sid, "cancelled", touch=False)
    await store._persist()
    daemon = Daemon(data_dir=data)
    try:
        daemon._prepare_restore()  # waiting, not yet surveyed
        rows = json.loads(await daemon._handle_list_sessions())["sessions"]
        (row,) = [r for r in rows if r["session_id"] == sid]
        assert row["state"] == "running" and row["event_count"] > 0
    finally:
        await daemon._shutdown()
