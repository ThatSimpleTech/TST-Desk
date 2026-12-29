"""Closing the engine's databases without waiting for the disk (TD-5603)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from tests.machine_helpers import Fleet, recv_until, window
from tests.test_two_daemons import _open
from tstd import data_version, sqlite_close
from tstd.audit import AuditStore
from tstd.mock import MockProvider, Script
from tstd.protocol import UserTurn
from tstd.session_index import SessionIndex
from tstd.sqlite_close import close_with_log
from tstd.undo_index import Index
from tstd.undo_pack import Pack, connect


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
    close_with_log(db, path)
    # The database is only written, and the disk only waited for, when the log is emptied.
    assert path.read_bytes() == before
    assert path.with_name("a.db-wal").read_bytes() == log
    with pytest.raises(sqlite3.ProgrammingError):
        db.execute("select 1")
    assert _rows(path) == list(range(50))
    assert not path.with_name("a.db-wal").exists()  # that connection closed the usual way


def test_closed_again_and_again_nothing_is_lost(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    close_with_log(_written(path), path)
    for x in range(50, 60):
        db = connect(path)
        db.execute("insert into t values(?)", (x,))
        close_with_log(db, path)
    assert _rows(path) == list(range(60))


def test_without_a_reader_it_closes_the_usual_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_reader(path: Path) -> sqlite3.Connection:
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(sqlite_close, "_reader", no_reader)
    path = tmp_path / "a.db"
    close_with_log(_written(path), path)
    assert not path.with_name("a.db-wal").exists()
    assert _rows(path) == list(range(50))


def test_no_file_is_made_in_a_newer_versions_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.db"
    close_with_log(_written(path), path)
    path.with_name("a.db-shm").unlink()
    there = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    newer = data_version.NewerData(99, "99.0.0")
    monkeypatch.setattr(data_version, "_read_only", newer)
    close_with_log(
        sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True),
        path,
    )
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
        one.close(at_quit=True)
    left = {p.name for p in tmp_path.glob("*.db-wal") if p.stat().st_size}
    assert left == {"audit.db-wal", "session_index.db-wal", "index.db-wal", "pack.db-wal"}
    again = Index(tmp_path / "index.db")
    assert again.get("path") == "x"
    again.close()


async def test_a_quit_waits_for_the_disk_as_little_with_many_chats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat list was written once for each open chat, one after the other, and each
    database emptied its log: with a busy disk the 5 s of a quit ended before that."""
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
            write(rows)

        monkeypatch.setattr(daemon._session_store, "_persist_sync", counted)
        await fleet.stop(daemon)
        assert 1 <= len(writes) <= 2
        logs = {p.name for p in (tmp_path / "d").glob("*.db-wal") if p.stat().st_size}
        assert logs == {"audit.db-wal", "session_index.db-wal"}
        # The next start reads it all from there.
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
    index.close(at_quit=True)
    there = {p.name for p in tmp_path.iterdir()}
    held = {p.name: p.read_bytes() for p in tmp_path.glob("*.db*") if not p.name.endswith("shm")}
    monkeypatch.setattr("tstd.session_index.read_only", lambda: object())
    index = SessionIndex(tmp_path)
    assert [hit.session_id for hit in index.search("zoneinfo")] == ["s1"]
    index.close()
    assert {p.name for p in tmp_path.iterdir()} == there
    assert {name: (tmp_path / name).read_bytes() for name in held} == held
