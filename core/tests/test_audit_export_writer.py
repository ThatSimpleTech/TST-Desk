"""The export reads what the usage report reads; locks are waited on as they should be.

TD-5420, review round 10:

1. The daemon's export opened a fresh store, which holds none of the
   writer's kept writes: a write kept on a lock was in the usage report but
   not in the export.
2. A memory-only run's export checked a new, empty in-memory store and read
   no files: it always refused, or held nothing.
3. Round 9's 1 s wait applied while migrations ran at open, so a 2 s lock on
   an older log put the whole run in memory.
4. A write the store kept was reported to the chat as "not being recorded".
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from tests.test_audit_close import busy, call, locked
from tstd.audit import MIGRATIONS, AuditStore, audit_db_path
from tstd.audit_open import MEMORY, open_audit_store
from tstd.audit_spend import IN_MEMORY_SOURCE
from tstd.audit_writer import AuditWriter
from tstd.daemon import Daemon
from tstd.protocol import Error
from tstd.session import Session
from tstd.store_recovery import Recovery


def _exported(resp: str) -> list[dict[str, Any]]:
    event = json.loads(resp)
    assert event["type"] == "usage_exported", event
    lines = Path(event["path"]).read_text().splitlines()
    return [json.loads(line) for line in lines]


def _arm(daemon: Daemon, store: AuditStore) -> AuditWriter:
    writer = AuditWriter(store)
    daemon._audit_writer = writer
    writer.start()
    return writer


async def _disarm(daemon: Daemon) -> None:
    writer = daemon._audit_writer
    if writer is not None:
        await writer.close()
        daemon._audit_writer = None
    await daemon._shutdown()


# ── Item 1: the export holds a kept write ────────────────────────────


async def test_the_daemons_export_holds_a_write_kept_on_a_lock(tmp_path: Path) -> None:
    data = tmp_path / "data"
    db = audit_db_path(data)
    store = busy(AuditStore(db), 50)
    store.record_session_attach("s1", "/ws", 1.0)
    call(store, 1.0)
    daemon = Daemon(data_dir=data)
    writer = _arm(daemon, store)
    try:
        with locked(db):
            writer._enqueue("s1", lambda: call(store, 9.0))
            await writer._queue.join()
        assert len(store._pending) == 1  # kept, not yet written
        # The export first: the usage report would land the kept write.
        rows = _exported(await daemon._usage_export("jsonl"))
        report = await daemon._usage_report()
        (session,) = [r for r in report.rows if r.bucket == "session"]
        assert sum(float(r["cost"]) for r in rows) == pytest.approx(session.cost)
        assert session.cost == pytest.approx(10.0)
    finally:
        await _disarm(daemon)


# ── Item 2: a memory-only run's export ───────────────────────────────


def _memory_only() -> Recovery:
    return Recovery(
        store="audit", kept_as="", from_backup=0, rebuilt=0, error="locked", memory_only=True
    )


async def test_a_memory_only_runs_export_holds_the_files_and_this_runs_rows(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    on_disk = AuditStore(audit_db_path(data))
    on_disk.record_session_attach("s1", "/ws", 1.0)
    call(on_disk, 1.0)
    on_disk.close()
    daemon = Daemon(data_dir=data)
    daemon._audit_recovery = _memory_only()
    memory = AuditStore(MEMORY)
    memory.record_session_attach("s1", "/ws", 1.0)
    call(memory, 2.0)
    _arm(daemon, memory)
    try:
        rows = _exported(await daemon._usage_export("jsonl"))
        assert sorted((r["source"], float(r["cost"])) for r in rows) == sorted(
            [("audit.db", 1.0), (IN_MEMORY_SOURCE, 2.0)]
        )
        kept = data / "audit.db.damaged-20250101T000000Z"
        kept.write_bytes(b"not a database at all")
        refused = json.loads(await daemon._usage_export("csv"))
        assert refused["type"] == "error" and refused["code"] == "export_failed"
        assert kept.name in refused["message"]
    finally:
        await _disarm(daemon)


async def test_a_memory_only_run_marks_every_record_when_a_set_aside_log_was_changed(
    tmp_path: Path,
) -> None:
    """TD-5420 review round 3: in memory, a real break still marks the usage records."""
    from tstd.audit_integrity import CHECK_FAILED
    from tstd.audit_tamper import record_note

    data = tmp_path / "data"
    on_disk = AuditStore(audit_db_path(data))
    on_disk.record_session_attach("s1", "/ws", 1.0)
    call(on_disk, 1.0)
    on_disk.close()
    record_note(data, "audit.db.tampered-20250101T000000Z", "a trigger was added")
    daemon = Daemon(data_dir=data)
    daemon._audit_recovery = _memory_only()
    memory = AuditStore(MEMORY)
    memory.record_session_attach("s1", "/ws", 1.0)
    call(memory, 2.0)
    _arm(daemon, memory)
    try:
        rows = _exported(await daemon._usage_export("jsonl"))
    finally:
        await _disarm(daemon)
    assert len(rows) == 2
    assert all(str(r["integrity"]).startswith(CHECK_FAILED) for r in rows), rows


# ── Item 3: 5 s while opening and migrating, 1 s once running ────────


def _older_log(db: Path) -> None:
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    AuditStore._migrate(conn, MIGRATIONS[:8])
    conn.close()


@contextmanager
def _held_for(db: Path, seconds: float) -> Iterator[None]:
    """Another connection holds a write lock on ``db`` for ``seconds``, from a thread."""
    taken = threading.Event()

    def hold() -> None:
        with locked(db):
            taken.set()
            time.sleep(seconds)

    holder = threading.Thread(target=hold)
    holder.start()
    taken.wait()
    try:
        yield
    finally:
        holder.join()


def test_an_older_log_locked_for_two_seconds_at_open_migrates_on_disk(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    _older_log(db)
    with _held_for(db, 2.0):
        store, recovery = open_audit_store(tmp_path)
    try:
        assert recovery is None or not recovery.memory_only
        assert str(store._live) == str(db)
        assert store.schema_version == len(MIGRATIONS)
        store.record_session_attach("s1", "/ws", 1.0)
        with locked(db):
            started = time.monotonic()
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                call(store, 9.0)
            took = time.monotonic() - started
        # About the running 1 s (a lock can be met twice in one write), not 5 s.
        assert 0.8 <= took < 3.0, took
    finally:
        store.close()


# ── Item 4: a kept write is not called lost ──────────────────────────


def _errors(session: Session) -> list[Error]:
    return [e for e in session.event_log.all_events if isinstance(e, Error)]


async def test_a_kept_write_says_it_is_kept_and_a_lost_one_says_not_recorded(
    tmp_path: Path,
) -> None:
    from tests.test_audit_close import _fill

    db = audit_db_path(tmp_path)
    store = busy(AuditStore(db), 50)
    session = Session("/ws")
    writer = AuditWriter(store)
    writer.start()
    writer.attach_session(session)
    await writer._queue.join()
    with locked(db):
        writer._enqueue(
            session.id,
            lambda: store.append_model_call(session.id, None, "brain", "m", 1, 0, 1, 9.0),
        )
        await writer._queue.join()
    (kept,) = _errors(session)
    assert kept.code == "audit_write_failed"
    assert "kept and retried" in kept.message
    assert "not being recorded" not in kept.message
    store._land_kept()  # the lock is gone: the kept write lands
    # A write really lost (a full disk) is told too, even after the kept one.
    _fill(store)
    writer._enqueue(
        session.id,
        lambda: store.append_tool_call(
            session.id, "t1", "shell", {"cmd": "x" * 200_000}, None, "success"
        ),
    )
    await writer._queue.join()
    (_, lost) = _errors(session)
    assert lost.code == "audit_write_failed"
    assert "not being recorded" in lost.message
    await writer.close()


# ── Round 10, found while fixing: a flush of buffered calls ───────────


async def test_every_buffered_call_is_kept_when_the_first_meets_a_lock(tmp_path: Path) -> None:
    """One kept call ended the flush: the calls after it were never written, kept or counted."""
    from tests.test_audit_writer import make_record

    db = audit_db_path(tmp_path)
    store = busy(AuditStore(db), 50)
    session = Session("/ws")
    writer = AuditWriter(store)
    writer.start()
    writer.attach_session(session)
    await writer._queue.join()
    for cost in (1.0, 2.0, 3.0):
        writer.record_model_call(session.id, make_record(cost=cost), is_classifier=False)
    with locked(db):
        writer._flush_pending_model_calls(session.id)
        await writer._queue.join()
        assert store.verify_chain().waiting == 3
    store._land_kept()
    costs = sorted(
        r[0] for r in sqlite3.connect(db).execute("SELECT cost FROM model_calls").fetchall()
    )
    assert costs == [1.0, 2.0, 3.0]
    await writer.close()


# ── Round 11: a write past the cap is lost; a flush tells a loss first ──


async def test_a_write_past_the_cap_is_told_as_lost_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tstd.audit_pending

    monkeypatch.setattr(tstd.audit_pending, "MAX_PENDING", 0)
    db = audit_db_path(tmp_path)
    store = busy(AuditStore(db), 50)
    session = Session("/ws")
    writer = AuditWriter(store)
    writer.start()
    writer.attach_session(session)
    await writer._queue.join()
    with locked(db):
        writer._enqueue(
            session.id,
            lambda: store.append_model_call(session.id, None, "brain", "m", 1, 0, 1, 9.0),
        )
        await writer._queue.join()
    (told,) = _errors(session)
    assert "not being recorded" in told.message
    report = store.verify_chain()
    assert (report.waiting, report.lost) == (0, 1)
    await writer.close()


async def test_a_flush_tells_a_lost_call_before_a_kept_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tstd.audit_writer
    from tests.test_audit_writer import make_record

    store = AuditStore(audit_db_path(tmp_path))
    session = Session("/ws")
    writer = AuditWriter(store)
    writer.start()
    writer.attach_session(session)
    await writer._queue.join()
    lost = sqlite3.OperationalError("database or disk is full")
    kept = sqlite3.OperationalError("database is locked")
    raised = iter([lost, kept])

    def failing(*_args: object, **_kwargs: object) -> None:
        raise next(raised)

    monkeypatch.setattr(tstd.audit_writer, "_write_model_call", failing)
    monkeypatch.setattr(store, "was_kept", lambda exc: exc is kept)
    for cost in (1.0, 2.0):
        writer.record_model_call(session.id, make_record(cost=cost), is_classifier=False)
    writer._flush_pending_model_calls(session.id)
    await writer._queue.join()
    (told,) = _errors(session)
    assert "not being recorded" in told.message
    await writer.close()
