"""Spend and caps survive a set-aside (TD-5420, review round 4, items 1 and 2).

After an audit.db was set aside (tampered, or damaged at open), a chat's
spend was read from the fresh file alone: a $30 chat read $0 with no
pause, so its spend cap reopened, and so did today's totals and the usage
report. Spend is now read from the live file plus every kept file of the
folder, read-only, summed by chat; one that cannot be read makes the spend
unknown (the chat pauses, JOURNEY1-14), never $0. The guard's own
memory-only fallback reads the file it could not move.
"""

from __future__ import annotations

import csv
import os
import sqlite3
import time
from pathlib import Path

import pytest

from tests.audit_chain_helpers import kept_files, raw
from tstd.audit import AuditStore, audit_db_path
from tstd.audit_open import open_audit_store
from tstd.audit_queries import export_csv, session_spend, usage_rollup
from tstd.audit_spend import COSTS
from tstd.audit_tamper import NOTE_FILE
from tstd.daemon import Daemon

_FORGE = "CREATE TRIGGER forge AFTER INSERT ON turns BEGIN SELECT 1; END;"


def _spent(data: Path, sid: str = "s1", cost: float = 30.0) -> Path:
    """A chat that spent ``cost`` today, in data/audit.db."""
    path = audit_db_path(data)
    store = AuditStore(path)
    try:
        store.append_session(sid, "/ws", 1.0)
        store.append_model_call(sid, None, "brain", "m", 100, 0, 10, cost, ts=time.time())
    finally:
        store.close()
    return path


def test_a_tampered_set_aside_keeps_the_chats_spend_and_todays_total(tmp_path: Path) -> None:
    db = _spent(tmp_path)
    raw(db, _FORGE)
    store = AuditStore(db)  # sets it aside and starts a new audit.db
    try:
        assert len(kept_files(db)) == 1
        store.append_session("s1", "/ws", 1.0)
        store.append_model_call("s1", None, "brain", "m", 1, 0, 1, 2.0, ts=time.time())
        prior = session_spend(store, "s1")
        assert prior.by_tier == {"brain": 32.0}
        assert prior.today_cost == 32.0
        assert session_spend(store, "another").total == 0
        (row,) = usage_rollup(store, "session")
        assert (row.key, row.cost) == ("s1", 32.0)
    finally:
        store.close()


def test_a_damaged_set_aside_at_open_keeps_the_chats_spend(tmp_path: Path) -> None:
    """ERR2B-06, on main before TD-5420: a log that will not migrate is kept as damaged."""
    db = _spent(tmp_path)
    raw(db, "ALTER TABLE schema_migrations RENAME COLUMN version TO v")
    # A call still only in the WAL: held open, so nothing checkpoints it.
    held = sqlite3.connect(db)
    held.execute("PRAGMA wal_autocheckpoint = 0")
    held.execute(
        "INSERT INTO model_calls (session_id, tier, model, prompt_tokens,"
        " cached_prompt_tokens, completion_tokens, cost, ts) VALUES ('s1', 'brain', 'm',"
        " 1, 0, 1, 5.0, ?)",
        (time.time(),),
    )
    held.commit()
    try:
        store, recovery = open_audit_store(tmp_path)
        try:
            assert recovery is not None and recovery.kept_as.startswith("audit.db.damaged-")
            assert (tmp_path / f"{recovery.kept_as}-wal").exists()
            assert session_spend(store, "s1").by_tier == {"brain": 35.0}
        finally:
            store.close()
    finally:
        held.close()


def test_a_kept_file_that_cannot_be_read_makes_spend_unknown_not_zero(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    audit_db_path(tmp_path).write_bytes(os.urandom(8192))
    store, recovery = open_audit_store(tmp_path)
    try:
        assert recovery is not None and recovery.kept_as.startswith("audit.db.damaged-")
        with caplog.at_level("WARNING", logger="tstd.audit_spend"):
            assert session_spend(store, "s1").total == 0
            assert usage_rollup(store, "day") == []
        assert any(recovery.kept_as in str(getattr(r, "extra_fields", "")) for r in caplog.records)
    finally:
        store.close()


def test_the_guards_memory_fallback_reads_the_file_it_could_not_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tstd.audit_guard.set_aside_kept", lambda _path, _kind: None)
    db = _spent(tmp_path)
    raw(db, _FORGE)
    store = AuditStore(db)
    try:
        store.append_session("s1", "/ws", 1.0)
        store.append_model_call("s1", None, "brain", "m", 1, 0, 1, 2.0, ts=time.time())
        assert str(store._live) == ":memory:"
        assert session_spend(store, "s1").by_tier == {"brain": 32.0}
    finally:
        store.close()


def test_an_unmovable_file_whose_spend_cannot_be_read_pauses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("tstd.audit_guard.set_aside_kept", lambda _path, _kind: None)
    db = _spent(tmp_path)
    raw(db, "DROP VIEW costs; DROP TABLE model_calls;")
    store = AuditStore(db)
    try:
        assert str(store._live) == ":memory:"
        with caplog.at_level("WARNING", logger="tstd.audit_spend"):
            assert session_spend(store, "s1").total == 0
        assert any("audit.db" in str(getattr(r, "extra_fields", "")) for r in caplog.records)
    finally:
        store.close()


def test_a_file_another_opener_set_aside_is_not_counted_twice(tmp_path: Path) -> None:
    db = _spent(tmp_path)
    writer = AuditStore(db)
    try:
        raw(db, _FORGE)
        AuditStore(db).close()  # a usage read sets it aside under the writer
        assert len(kept_files(db)) == 1
        assert session_spend(writer, "s1").by_tier == {"brain": 30.0}
    finally:
        writer.close()


async def test_the_daemon_carries_spend_across_a_set_aside_and_pauses_when_unreadable(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    data = tmp_path / "data"
    db = _spent(data)
    raw(db, _FORGE)
    AuditStore(db).close()
    daemon = Daemon(data_dir=data)
    try:
        assert (await daemon._prior_spend("s1")).by_tier == {"brain": 30.0}
        report = await daemon._usage_report()
        assert {(r.bucket, r.key, r.cost) for r in report.rows if r.bucket == "session"} == {
            ("session", "s1", 30.0)
        }
        (kept,) = kept_files(db)
        kept.write_bytes(b"not a database at all")
        with caplog.at_level("WARNING", logger="tstd.audit_spend"):
            prior = await daemon._prior_spend("s1")
        assert prior.total == 0
        assert any(kept.name in str(getattr(r, "extra_fields", "")) for r in caplog.records)
    finally:
        await daemon._shutdown()


def test_the_inline_costs_query_matches_the_view(tmp_path: Path) -> None:
    db = _spent(tmp_path)
    store = AuditStore(db)
    try:
        store.append_model_call("s1", None, "worker", "m", 3, 1, 2, 0.5, True, ts=time.time())
        view = store._conn.execute("SELECT * FROM costs ORDER BY 1, 2, 3, 4").fetchall()
        inline = store._conn.execute(f"SELECT * FROM {COSTS} ORDER BY 1, 2, 3, 4").fetchall()
        assert view == inline and view
    finally:
        store.close()


def test_the_export_adds_up_to_the_usage_report_and_names_each_rows_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Review round 5, item 5: export matches usage report and warns on unreadable kept files."""
    db = _spent(tmp_path)
    raw(db, _FORGE)
    store = AuditStore(db)
    try:
        store.append_session("s1", "/ws", 1.0)
        store.append_model_call("s1", None, "brain", "m", 1, 0, 1, 2.0, ts=time.time())
        (kept,) = kept_files(db)
        with caplog.at_level("WARNING", logger="tstd.audit_queries"):
            assert export_csv(store, tmp_path / "warned.csv") == 2
        assert any("audit integrity warning" in r.message for r in caplog.records)
        (tmp_path / NOTE_FILE).unlink()  # dealt with, as Doctor's fix says
        out = tmp_path / "calls.csv"
        assert export_csv(store, out) == 2
        with out.open(newline="") as f:
            rows = list(csv.DictReader(f))
        assert sorted((r["source"], float(r["cost"])) for r in rows) == sorted(
            [(kept.name, 30.0), ("audit.db", 2.0)]
        )
        (row,) = usage_rollup(store, "session")
        assert sum(float(r["cost"]) for r in rows) == row.cost == 32.0
        kept.write_bytes(b"not a database at all")
        caplog.clear()
        with caplog.at_level("WARNING", logger="tstd.audit_spend"):
            assert export_csv(store, tmp_path / "unreadable.csv") == 1
        assert any(kept.name in str(getattr(r, "extra_fields", "")) for r in caplog.records)
    finally:
        store.close()
