"""Every way a file stops being ours ends in a set-aside, never lost rows (TD-5420, round 4).

Items 3-7 of review round 4: garbage renamed over a live audit.db and a
trigger whose name is not UTF-8 made every write raise; a table rebuilt
identically with its schema version put back made every append "malformed";
concurrent set-asides lost note entries and rows; the 20-note cap dropped
kept names; and a set-aside between a turn row and its model call lost the
call.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from tests.audit_chain_helpers import fill, kept_files, raw
from tstd import audit_guard
from tstd.audit import AuditStore, audit_db_path
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_insert import ChainTx
from tstd.audit_open import open_audit_store
from tstd.audit_queries import session_spend
from tstd.audit_structure import expected_master
from tstd.audit_tamper import NOTE_FILE, UNMOVED, Kind, read_notes, record_note

_FORGE = "CREATE TRIGGER forge AFTER INSERT ON turns BEGIN SELECT 1; END;"


def _damaged(db: Path) -> list[Path]:
    found = db.parent.glob(f"{db.name}.damaged-*")
    return sorted(p for p in found if not p.name.endswith(("-wal", "-shm")))


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = audit_db_path(tmp_path)
    store = AuditStore(path)
    fill(store)
    store.close()
    return path


def _turns(store: AuditStore) -> list[tuple[str, int]]:
    rows = store._conn.execute("SELECT session_id, tokens FROM turns ORDER BY id").fetchall()
    return [(str(s), int(t)) for s, t in rows]


# ── Item 3 ────────────────────────────────────────────────────────────


def test_garbage_renamed_over_a_live_log_is_set_aside_as_damaged(db: Path) -> None:
    store = AuditStore(db)
    try:
        store.record_session_attach("s1", "/ws", 5000.0)
        junk = db.with_name("junk")
        junk.write_bytes(os.urandom(8192))
        os.replace(junk, db)
        store.append_turn("s1", 9, "brain", 7, 0.5, 0.1, ts=2000.0)
        assert _turns(store) == [("s1", 7)]
        (kept,) = _damaged(db)
        assert not kept_files(db)
        report = store.verify_chain()
        assert [n.kept_as for n in report.set_aside] == [kept.name]
        row = audit_doctor_row(report)
        assert row.status == "fail" and kept.name in row.detail
    finally:
        store.close()


def _bad_name_trigger(path: Path) -> None:
    """A trigger named with a byte that is not UTF-8, as raw bytes in sqlite_master."""
    conn = sqlite3.connect(path)
    try:
        conn.execute(_FORGE.rstrip(";"))
        version = conn.execute("PRAGMA schema_version").fetchone()[0]
        conn.execute("PRAGMA writable_schema=ON")
        conn.execute(
            "UPDATE sqlite_master SET name = CAST(? AS TEXT), sql = CAST(? AS TEXT)"
            " WHERE name = 'forge'",
            (b"forg\xff", b'CREATE TRIGGER "forg\xff" AFTER INSERT ON turns BEGIN SELECT 1; END'),
        )
        conn.execute(f"PRAGMA schema_version = {version + 1}")
        conn.commit()
    finally:
        conn.close()


def test_a_trigger_named_in_bad_utf8_is_tampering_at_open_not_damage(db: Path) -> None:
    _bad_name_trigger(db)
    store, recovery = open_audit_store(db.parent)
    try:
        assert recovery is None, "not filed as damaged"
        (kept,) = kept_files(db)
        row = audit_doctor_row(store.verify_chain())
        assert row.status == "fail" and kept.name in row.detail and "forg" in row.detail
    finally:
        store.close()


def test_a_trigger_named_in_bad_utf8_while_running_sets_it_aside(db: Path) -> None:
    store = AuditStore(db)
    try:
        store.record_session_attach("s1", "/ws", 5000.0)
        _bad_name_trigger(db)
        store.append_turn("s1", 9, "brain", 7, 0.5, 0.1, ts=2000.0)
        assert _turns(store) == [("s1", 7)]
        assert len(kept_files(db)) == 1
        assert [n.kept_as for n in read_notes(db.parent)] == [kept_files(db)[0].name]
    finally:
        store.close()


# ── Item 4 ────────────────────────────────────────────────────────────


def _rebuild_identically(path: Path, table: str) -> None:
    """Drop and recreate ``table`` with the same SQL at a new page; put schema_version back."""
    conn = sqlite3.connect(path)
    try:
        version = conn.execute("PRAGMA schema_version").fetchone()[0]
        made = sorted(
            (e for e in expected_master() if e[2] == table or e[1] == "costs"),
            key=lambda e: e[0] != "table",
        )
        conn.executescript(
            "PRAGMA foreign_keys=OFF; BEGIN;"
            f" CREATE TEMP TABLE keep AS SELECT * FROM {table}; DROP VIEW costs;"
            f" DROP TABLE {table}; CREATE TABLE pad(x); INSERT INTO pad VALUES (randomblob(9000));"
            + "".join(f" {e[3]};" for e in made if e[3])
            + f" INSERT INTO {table} SELECT * FROM keep; DROP TABLE pad; COMMIT;"
        )
        conn.execute("PRAGMA writable_schema=ON")
        conn.execute(f"PRAGMA schema_version = {version}")
        conn.commit()
    finally:
        conn.close()


def test_a_table_rebuilt_behind_the_connection_is_reopened_and_written(db: Path) -> None:
    store = AuditStore(db)
    try:
        store.record_session_attach("s1", "/ws", 5000.0)
        _rebuild_identically(db, "model_calls")
        store.append_model_call("s1", None, "brain", "m", 1, 0, 1, 4.0, ts=time.time())
        assert not kept_files(db) and not _damaged(db)
        assert session_spend(store, "s1").by_tier == {"brain": 4.0}
        assert store.verify_chain().ok
    finally:
        store.close()


def test_a_write_still_malformed_after_a_reopen_sets_it_aside_as_damaged(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = AuditStore(db)
    calls: list[int] = []
    real = ChainTx.insert

    def insert(tx: ChainTx, table: str, values: dict[str, object]) -> int:
        calls.append(1)
        if len(calls) <= 2:
            raise sqlite3.DatabaseError("database disk image is malformed")
        return real(tx, table, values)

    monkeypatch.setattr(ChainTx, "insert", insert)
    try:
        store.append_session("s7", "/w", 1)
        assert len(calls) == 3
        (kept,) = _damaged(db)
        assert [n.kept_as for n in read_notes(db.parent)] == [kept.name]
        assert store._conn.execute("SELECT session_id FROM sessions").fetchall() == [("s7",)]
    finally:
        store.close()


# ── Item 5 ────────────────────────────────────────────────────────────


def test_concurrent_set_asides_keep_one_file_one_note_and_every_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = audit_guard.set_aside_kept

    def slow(path: Path, kind: Kind) -> Path | None:
        time.sleep(0.05)  # between deciding to move the file and moving it
        return real(path, kind)

    monkeypatch.setattr(audit_guard, "set_aside_kept", slow)
    for n in range(3):
        db = audit_db_path(tmp_path / f"d{n}")
        stores = [AuditStore(db) for _ in range(6)]
        try:
            for i, store in enumerate(stores):
                store.record_session_attach(f"s{i}", "/ws", 5000.0)
            raw(db, _FORGE)
            gate = threading.Barrier(len(stores))
            errors: list[str] = []

            def write(
                i: int, store: AuditStore, gate: threading.Barrier, errors: list[str]
            ) -> None:
                gate.wait()
                try:
                    store.append_turn(f"s{i}", 1, "brain", 100 + i, 0.5, 0.1, ts=2000.0)
                except Exception as exc:
                    errors.append(repr(exc))

            threads = [
                threading.Thread(target=write, args=(i, s, gate, errors))
                for i, s in enumerate(stores)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            assert errors == []
            kept = kept_files(db)
            notes = read_notes(db.parent)
            assert len(kept) == 1, kept
            assert [n.kept_as for n in notes] == [kept[0].name], notes
            reader = AuditStore(db)
            try:
                tokens = sorted(t for _s, t in _turns(reader))
            finally:
                reader.close()
            assert tokens == [100 + i for i in range(len(stores))]
        finally:
            for store in stores:
                store.close()


def test_concurrent_notes_lose_no_entry(tmp_path: Path) -> None:
    gate = threading.Barrier(16)

    def note(i: int) -> None:
        gate.wait()
        record_note(tmp_path, f"audit.db.tampered-{i}", "why")

    threads = [threading.Thread(target=note, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    names = sorted(n.kept_as for n in read_notes(tmp_path))
    assert names == sorted(f"audit.db.tampered-{i}" for i in range(16))


# ── Item 6 ────────────────────────────────────────────────────────────


def test_every_kept_name_stays_and_unmovable_notes_are_counted(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for i in range(25):
        record_note(db.parent, f"audit.db.tampered-{i}", "a trigger")
    monkeypatch.setattr("tstd.audit_guard.set_aside_kept", lambda _path, _kind: None)
    raw(db, _FORGE)
    for _ in range(3):  # every reopen of a file that cannot be moved
        AuditStore(db).close()
    notes = read_notes(db.parent)
    assert [n.kept_as for n in notes[:25]] == [f"audit.db.tampered-{i}" for i in range(25)]
    (stuck,) = notes[25:]
    assert stuck.kept_as == "" and stuck.why.startswith(UNMOVED) and stuck.count == 3
    store = AuditStore(db)
    try:
        detail = audit_doctor_row(store.verify_chain()).detail
        assert "audit.db.tampered-0 " in detail and "4 times" in detail
    finally:
        store.close()
    assert (db.parent / NOTE_FILE).exists()


# ── Item 7 ────────────────────────────────────────────────────────────


async def test_a_set_aside_between_a_turn_and_its_model_call_replays_both(db: Path) -> None:
    from datetime import datetime

    from tstd.audit_writer import AuditWriter
    from tstd.cost import CallRecord
    from tstd.protocol import TurnComplete
    from tstd.session import Session

    store = AuditStore(db)
    session = Session("/ws")
    writer = AuditWriter(store)
    writer.start()
    try:
        writer.attach_session(session)
        await writer.read_spend(session.id)  # the attach row is written
        # The change lands after the turn row, at its model call: a row that
        # does not read back as written.
        store._conn.execute(
            "CREATE TEMP TRIGGER late AFTER INSERT ON main.model_calls"
            " WHEN NEW.row_hash IS NOT NULL"
            " BEGIN UPDATE model_calls SET tier = 'forged' WHERE rowid = NEW.rowid; END"
        )
        record = CallRecord(
            tier="brain",
            model="m",
            prompt_tokens=10,
            cached_prompt_tokens=0,
            completion_tokens=5,
            uncached_prompt_tokens=10,
            prompt_cost=6.0,
            cached_cost=0.0,
            completion_cost=0.0,
            cost=6.0,
            timestamp=datetime.now(),
        )
        writer.record_model_call(session.id, record, is_classifier=False)
        await session.event_log.add(
            TurnComplete(
                session_id=session.id, tokens=15, cost=6.0, tier="brain", duration=0.1, seq=1
            )
        )
        prior = await writer.read_spend(session.id)
        assert not writer.degraded
        assert prior.by_tier == {"brain": 6.0}, "counted once, in the new database"
        assert len(kept_files(db)) == 1
        (turn,) = store._conn.execute("SELECT turn_key FROM turns").fetchall()
        calls = store._conn.execute("SELECT turn_key, tier, cost FROM model_calls").fetchall()
        assert calls == [(turn[0], "brain", 6.0)]
    finally:
        await writer.close()
