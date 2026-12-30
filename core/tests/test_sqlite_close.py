"""Closing the engine's databases at a quit, however busy the disk is (TD-5603)."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

import pytest

from tests.machine_helpers import Fleet, recv_until, window
from tests.test_two_daemons import _open
from tstd import daemon as daemon_module
from tstd import data_version, sqlite_close
from tstd.audit import AuditStore
from tstd.mock import MockProvider, Script
from tstd.protocol import UserTurn
from tstd.session_index import SessionIndex
from tstd.sqlite_close import close_by
from tstd.sqlite_look import from_a_copy, has_log
from tstd.undo_index import Index
from tstd.undo_pack import Pack, connect

LATE = 0.0  # a moment that is over: no disk answers before it


def _rows(path: Path) -> list[int]:
    db = sqlite3.connect(path)
    try:
        assert db.execute("pragma integrity_check").fetchone() == ("ok",)
        return [x for (x,) in db.execute("select x from t order by x")]
    finally:
        db.close()


def _written(path: Path) -> sqlite3.Connection:
    db = connect(path)
    db.execute("create table t(x)")
    db.executemany("insert into t values(?)", [(x,) for x in range(50)])
    return db


def test_the_log_stays_and_nothing_is_written_into_the_database(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    db = _written(path)
    before = path.read_bytes()
    log = path.with_name("a.db-wal").read_bytes()
    close_by(db, path, LATE)
    # The database is only written, and the disk only waited for, when the log is emptied.
    assert path.read_bytes() == before
    assert path.with_name("a.db-wal").read_bytes() == log
    with pytest.raises(sqlite3.ProgrammingError):
        db.execute("select 1")
    assert _rows(path) == list(range(50))
    assert not path.with_name("a.db-wal").exists()  # that connection closed the usual way


def test_while_the_disk_answers_the_log_is_emptied(tmp_path: Path) -> None:
    """An older version that only reads the folder finds all of it, and makes no file there."""
    path = tmp_path / "a.db"
    close_by(_written(path), path, time.monotonic() + 60)
    assert [p.name for p in tmp_path.iterdir()] == ["a.db"]
    assert _rows(path) == list(range(50))


def test_a_disk_that_answers_too_late_is_waited_for_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[int] = []
    until = time.monotonic() + 60

    def slow(file: int) -> None:
        waits.append(file)
        monkeypatch.setattr(time, "monotonic", lambda: until + 1)

    monkeypatch.setattr(os, "fsync", slow)
    for name in ("a.db", "b.db"):
        close_by(_written(tmp_path / name), tmp_path / name, until)
        assert (tmp_path / f"{name}-wal").stat().st_size
    assert len(waits) == 1


def test_a_left_log_is_read_with_no_file_made(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    assert not has_log(path)
    close_by(_written(path), path, LATE)
    path.with_name("a.db-shm").unlink()
    there = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert has_log(path)
    copy = from_a_copy(path)
    assert [x for (x,) in copy.execute("select x from t order by x")] == list(range(50))
    copy.close()
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == there
    for file in (path, path.with_name("a.db-wal")):
        file.write_bytes(b"no database, but long enough to be read as one" * 20)
    with pytest.raises(sqlite3.DatabaseError):
        from_a_copy(path)
    path.unlink()
    with pytest.raises(sqlite3.OperationalError):
        from_a_copy(path)


def test_closed_again_and_again_nothing_is_lost(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    close_by(_written(path), path, LATE)
    for x in range(50, 60):
        db = connect(path)
        db.execute("insert into t values(?)", (x,))
        close_by(db, path, LATE)
    assert _rows(path) == list(range(60))


def test_without_a_reader_it_closes_the_usual_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_reader(path: Path) -> sqlite3.Connection:
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(sqlite_close, "_reader", no_reader)
    path = tmp_path / "a.db"
    close_by(_written(path), path, LATE)
    assert not path.with_name("a.db-wal").exists()
    assert _rows(path) == list(range(50))


def test_no_file_is_made_in_a_newer_versions_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.db"
    close_by(_written(path), path, LATE)
    path.with_name("a.db-shm").unlink()
    there = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    newer = data_version.NewerData(99, "99.0.0")
    monkeypatch.setattr(data_version, "_read_only", newer)
    close_by(sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True), path, LATE)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == there


def test_the_engines_own_databases_close_that_way(tmp_path: Path) -> None:
    audit = AuditStore(tmp_path / "audit.db")
    audit.append_session("s1", "/w", 1.0)
    search = SessionIndex(tmp_path)
    assert search.indexed_seq("s1") == 0
    index = Index(tmp_path / "index.db")
    index.note("path", "x")
    pack = Pack(tmp_path)
    pack.note_folder("k", b"/w")
    for one in (audit, search, index, pack):
        one.close(until=LATE)
    left = {p.name for p in tmp_path.glob("*.db-wal") if p.stat().st_size}
    assert left == {"audit.db-wal", "session_index.db-wal", "index.db-wal", "pack.db-wal"}
    again = Index(tmp_path / "index.db")
    assert again.get("path") == "x"
    again.close()


@pytest.mark.parametrize("quick", [True, False])
async def test_a_quit_waits_for_the_disk_as_little_with_many_chats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quick: bool
) -> None:
    """The chat list was written once for each open chat, one after the other, and each
    database emptied its log: with a busy disk the 5 s of a quit ended before that."""
    monkeypatch.setattr(daemon_module, "QUIT_EMPTIES_LOGS_SECONDS", 60.0 if quick else LATE)
    fleet = Fleet(monkeypatch)
    try:
        provider = MockProvider(default=Script(kind="text", content="Fine."))
        daemon = await fleet.start(tmp_path / "d", provider=provider)
        async with window(daemon) as ws:
            chats = [await _open(ws, tmp_path / "ws") for _ in range(8)]
            await ws.send(json.dumps({"type": "attach", "session_id": chats[0], "from_seq": 1}))
            message = {"type": "user_message", "session_id": chats[0], "content": "hello"}
            await ws.send(json.dumps(message))
            await recv_until(ws, lambda f: f.get("type") == "turn_complete")
        writes: list[int] = []
        write = daemon._session_store._persist_sync

        def counted(rows: list[dict[str, object]]) -> None:
            writes.append(len(rows))
            time.sleep(0.2)  # a busy disk: what comes meanwhile shares the next write
            write(rows)

        monkeypatch.setattr(daemon._session_store, "_persist_sync", counted)
        await fleet.stop(daemon)
        assert 1 <= len(writes) <= 2
        logs = {p.name for p in (tmp_path / "d").glob("*.db-*")}
        assert (logs == set()) is quick
        assert quick or {"audit.db-wal", "session_index.db-wal"} <= logs
        # The next start reads it all, from there too.
        again = await fleet.start(tmp_path / "d", provider=provider)
        assert [hit.session_id for hit in again._session_index.search("hello")] == [chats[0]]
        assert again._audit_writer is not None
        assert (await again._audit_writer.verify_chain()).ok
    finally:
        await fleet.close()


def test_what_a_newer_versions_quit_left_in_the_log_is_searched_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = SessionIndex(tmp_path)
    index.observe(UserTurn(session_id="s1", turn_id="t1", content="about zoneinfo", seq=1))
    index.flush()
    index.close(until=LATE)
    there = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    monkeypatch.setattr("tstd.session_index.read_only", lambda: object())
    index = SessionIndex(tmp_path)
    assert [hit.session_id for hit in index.search("zoneinfo")] == ["s1"]
    index.close()
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == there


async def test_wal_budget_starts_after_slow_runner_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W3B-11: a turn finishing within LAST_WORDS_SECONDS (1.0 s) during runner.cancel must not
    consume the 0.5 s SQLite WAL checkpoint budget."""
    import asyncio

    from tstd.session import Session, SessionRunner

    # Avoid host-disk contention flakes so the test measures the _logs_until ordering cleanly.
    monkeypatch.setattr(os, "fsync", lambda _fd: None)
    fleet = Fleet(monkeypatch)
    try:
        provider = MockProvider(default=Script(kind="text", content="Fine."))
        daemon = await fleet.start(tmp_path / "d", provider=provider)
        async with window(daemon) as ws:
            sid = await _open(ws, tmp_path / "ws")
            await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
            await ws.send(json.dumps({"type": "user_message", "session_id": sid, "content": "hi"}))
            await recv_until(ws, lambda f: f.get("type") == "turn_complete")

        # Register a session whose runner finishes gracefully in 0.65 s (> 0.5 s, < 1.0 s).
        slow_sess = await daemon.session_registry.create(str(tmp_path / "ws"))
        started = asyncio.Event()
        cancel_done_at: list[float] = []

        async def slow_loop(_s: Session) -> None:
            started.set()
            await slow_sess.wait_for_cancel()
            await asyncio.sleep(0.65)
            cancel_done_at.append(time.monotonic())

        runner = SessionRunner(slow_sess, slow_loop)
        await daemon.session_registry.register_runner(slow_sess.id, runner)
        await runner.start()
        await started.wait()

        await fleet.stop(daemon)
        assert cancel_done_at and daemon._logs_until is not None
        assert daemon._logs_until >= cancel_done_at[0]
        left = {p.name for p in (tmp_path / "d").glob("*.db-wal") if p.stat().st_size}
        assert left == set(), f"uncheckpointed WAL files left after clean quit: {left}"
    finally:
        await fleet.close()
