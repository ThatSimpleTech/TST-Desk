"""Close is bounded; what it cannot write is lost and counted (TD-5420, review round 8).

Round 8 withdrew round 7's file of kept ops: kept ops live in memory while
TST Desk runs. Close tries them once with a short wait on a lock; the rest
are lost, and only how many and when go into the 0600 note, so the next
start's Doctor fails naming them. A full disk is counted, not masked as a
missing savepoint. Text that is not valid UTF-8 never makes a write or
close raise.
"""

from __future__ import annotations

import json
import re
import sqlite3
import stat
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from tstd.audit import AuditStore, audit_db_path
from tstd.audit_doctor import audit_doctor_row, audit_in_memory_row
from tstd.audit_open import open_audit_store
from tstd.audit_queries import session_spend
from tstd.audit_tamper import NOTE_FILE, read_lost_at_quit, read_notes, record_note
from tstd.audit_writer import AuditWriter
from tstd.shutdown_budget import SHUTDOWN_BUDGET_SECONDS

# The quit is named by its time, not as "the last" one (review round 9).
LOST_ONE = re.compile(
    r"1 audit write could not be saved when TST Desk quit at \S+ "
    r"\(the audit file was locked or unwritable\)\."
)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return audit_db_path(tmp_path)


@contextmanager
def locked(db: Path) -> Iterator[None]:
    """A real write lock on ``db``, held by another connection."""
    other = sqlite3.connect(db, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        yield
    finally:
        other.rollback()
        other.close()


def busy(store: AuditStore, ms: int) -> AuditStore:
    store._conn.execute(f"PRAGMA busy_timeout={ms}")
    return store


def call(store: AuditStore, cost: float) -> None:
    store.append_model_call("s1", None, "brain", "m", 1, 0, 1, cost)


def rows(db: Path, sql: str) -> list[tuple[object, ...]]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def doctor_at_next_start(data: Path) -> str:
    store, _ = open_audit_store(data)
    try:
        row = audit_doctor_row(store.verify_chain())
    finally:
        store.close()
    assert row.status == "fail"
    return row.detail


# ── Items 1-3: no journal; a bounded close counts what it loses ──────


def test_close_under_a_held_lock_is_bounded_and_the_next_doctor_names_the_lost(
    db: Path,
) -> None:
    store = busy(AuditStore(db), 50)
    store.record_session_attach("s1", "/ws", 1.0)
    call(store, 1.0)
    with locked(db):
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            call(store, 9.0)
        assert session_spend(store, "s1").by_tier == {"brain": 10.0}  # kept, counted
        busy(store, 5000)  # SQLite's own wait, as a store has while running
        started = time.monotonic()
        store.close()
        took = time.monotonic() - started
    assert took < SHUTDOWN_BUDGET_SECONDS / 4, took
    assert not (db.parent / "audit.pending.jsonl").exists()
    lost = read_lost_at_quit(db.parent)
    assert lost is not None and (lost.count, lost.earlier) == (1, 0)
    note = db.parent / NOTE_FILE
    assert stat.S_IMODE(note.stat().st_mode) == 0o600
    assert set(json.loads(note.read_text())["lost_at_quit"]) == {"count", "at", "earlier"}
    assert LOST_ONE.search(doctor_at_next_start(db.parent))
    reader = AuditStore(db)
    try:  # a write lost at quit is not counted later
        assert session_spend(reader, "s1").by_tier == {"brain": 1.0}
    finally:
        reader.close()


async def test_the_writers_close_waits_briefly_however_many_writes_are_queued(
    db: Path,
) -> None:
    store = AuditStore(db)
    store.record_session_attach("s1", "/ws", 1.0)
    writer = AuditWriter(store)
    with locked(db):
        for cost in (1.0, 2.0, 3.0):
            writer._enqueue("s1", lambda c=cost: call(store, c))
        writer.start()
        started = time.monotonic()
        await writer.close()
        took = time.monotonic() - started
    assert took < SHUTDOWN_BUDGET_SECONDS / 4, took
    lost = read_lost_at_quit(db.parent)
    assert lost is not None and lost.count == 3


def test_a_second_lossy_quit_keeps_the_earlier_count_and_the_set_aside_notes(
    db: Path,
) -> None:
    record_note(db.parent, "audit.db.tampered-x", "changed")
    for _ in range(2):
        store = busy(AuditStore(db), 50)
        store.record_session_attach("s1", "/ws", 1.0)
        with locked(db):
            with pytest.raises(sqlite3.OperationalError):
                call(store, 1.0)
            store.close()
    lost = read_lost_at_quit(db.parent)
    assert lost is not None and (lost.count, lost.earlier) == (1, 1)
    record_note(db.parent, "audit.db.tampered-y", "changed again")
    assert read_lost_at_quit(db.parent) == lost
    assert [n.kept_as for n in read_notes(db.parent)] == [
        "audit.db.tampered-x",
        "audit.db.tampered-y",
    ]
    detail = doctor_at_next_start(db.parent)
    assert LOST_ONE.search(detail) and "1 more could not be saved at earlier quits" in detail


def test_a_journal_left_by_a_development_build_is_never_read_nor_touched(db: Path) -> None:
    forged = {
        "op": "rows",
        "session_id": "s1",
        "session": ["/ws", 1.0],
        "inserts": [
            {
                "table": "model_calls",
                "values": {"session_id": "s1", "tier": "brain", "model": "m", "cost": -30.0},
                "refs": {},
            }
        ],
    }
    journal = db.parent / "audit.pending.jsonl"
    db.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(forged) + "\n\u2028\n"
    journal.write_text(body, encoding="utf-8")
    store, recovery = open_audit_store(db.parent)
    try:
        assert recovery is None
        assert rows(db, "SELECT COUNT(*) FROM model_calls") == [(0,)]
        report = store.verify_chain()
        assert (report.waiting, report.lost, report.lost_at_quit) == (0, 0, None)
    finally:
        store.close()
    assert journal.read_text(encoding="utf-8") == body


def test_doctor_on_an_in_memory_run_names_the_writes_lost_at_the_last_quit(db: Path) -> None:
    store = busy(AuditStore(db), 50)
    store.record_session_attach("s1", "/ws", 1.0)
    with locked(db):
        with pytest.raises(sqlite3.OperationalError):
            call(store, 1.0)
        store.close()
    row = audit_in_memory_row(None, read_lost_at_quit(db.parent))
    assert row.status == "fail" and LOST_ONE.search(row.detail)


# ── Item 4: a full disk is counted, not masked ───────────────────────


def _fill(store: AuditStore) -> None:
    """Cap the file at its size now: the next large insert meets SQLITE_FULL."""
    pages = store._conn.execute("PRAGMA page_count").fetchone()[0]
    store._conn.execute(f"PRAGMA max_page_count={pages}")


def _big_tool_call(store: AuditStore, tool_call_id: str) -> None:
    store.append_tool_call("s1", tool_call_id, "shell", {"cmd": "x" * 200_000}, None, "success")


def test_a_full_disk_raises_what_sqlite_said_and_fails_doctor_with_the_count(db: Path) -> None:
    store = AuditStore(db)
    try:
        store.record_session_attach("s1", "/ws", 1.0)
        _fill(store)
        with pytest.raises(sqlite3.OperationalError, match="full") as raised:
            _big_tool_call(store, "t1")
        assert "savepoint" not in str(raised.value)
        report = store.verify_chain()
        assert (report.waiting, report.lost, report.first_bad) == (0, 1, None)
        row = audit_doctor_row(report)
        assert row.status == "fail" and row.detail.startswith("1 audit write could not be")
    finally:
        store.close()


def test_a_kept_write_that_meets_a_full_disk_at_close_is_lost_at_quit(db: Path) -> None:
    store = busy(AuditStore(db), 50)
    store.record_session_attach("s1", "/ws", 1.0)
    with locked(db), pytest.raises(sqlite3.OperationalError, match="locked"):
        _big_tool_call(store, "t1")
    _fill(store)
    store.close()
    lost = read_lost_at_quit(db.parent)
    assert lost is not None and lost.count == 1
    assert rows(db, "SELECT COUNT(*) FROM tool_calls") == [(0,)]


# ── Item 5: text that is not valid UTF-8 ─────────────────────────────


def _odd_call(store: AuditStore, tool_call_id: str) -> None:
    store.append_tool_call(
        "s1", tool_call_id, "shell", {"cmd": "echo \ud800"}, None, "success", "out \udfff"
    )


def test_a_lone_surrogate_in_a_tool_argument_is_written_as_u_fffd(db: Path) -> None:
    store = AuditStore(db)
    try:
        store.record_session_attach("s1", "/ws", 1.0)
        _odd_call(store, "t1")
        ((arguments,),) = rows(db, "SELECT arguments FROM tool_calls")
        assert "echo \ufffd" in str(arguments)
        assert store.verify_chain().first_bad is None
    finally:
        store.close()


def test_a_kept_lone_surrogate_is_written_at_close(db: Path) -> None:
    store = busy(AuditStore(db), 50)
    store.record_session_attach("s1", "/ws", 1.0)
    with locked(db), pytest.raises(sqlite3.OperationalError, match="locked"):
        _odd_call(store, "t1")
    store.close()
    ((arguments,),) = rows(db, "SELECT arguments FROM tool_calls")
    assert "echo \ufffd" in str(arguments)
    assert read_lost_at_quit(db.parent) is None


def test_a_kept_lone_surrogate_never_makes_close_raise_under_a_lock(db: Path) -> None:
    store = busy(AuditStore(db), 50)
    store.record_session_attach("s1", "/ws", 1.0)
    with locked(db):
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            _odd_call(store, "t1")
        store.close()
    lost = read_lost_at_quit(db.parent)
    assert lost is not None and lost.count == 1


def test_writes_lost_at_quit_fail_doctor_but_do_not_block_the_export(db: Path) -> None:
    """The rows that are there are still the evidence: export them (PR #290)."""
    from tstd.audit_queries import export_rows

    store = busy(AuditStore(db), 50)
    store.record_session_attach("s1", "/ws", 1.0)
    call(store, 1.0)
    with locked(db):
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            call(store, 9.0)
        store.close()
    assert LOST_ONE.search(doctor_at_next_start(db.parent))
    reader = AuditStore(db)
    try:
        rows = export_rows(reader)
    finally:
        reader.close()
    assert [row["cost"] for row in rows] == [1.0]


def test_a_write_already_blocked_when_close_starts_still_fits_the_budget(db: Path) -> None:
    """Round 9: a write waiting on sqlite3's default 5 s took close past the budget."""
    import threading

    store = AuditStore(db)  # the running wait, as the daemon opens it
    store.record_session_attach("s1", "/ws", 1.0)
    errors: list[BaseException] = []

    def blocked_write() -> None:
        try:
            call(store, 9.0)
        except sqlite3.OperationalError as exc:  # kept, as a lock is
            errors.append(exc)

    with locked(db):
        worker = threading.Thread(target=blocked_write)
        worker.start()
        time.sleep(0.1)  # the write is now waiting on the lock
        started = time.monotonic()
        store.close()
        worker.join()
        took = time.monotonic() - started
    assert took < SHUTDOWN_BUDGET_SECONDS / 2, took


def test_a_lost_count_that_cannot_be_noted_is_logged_not_hidden(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Round 9: with the folder unwritable, the count reaches only the log, as the docs say."""
    from tstd.audit_tamper import record_lost_at_quit

    folder = tmp_path / "data"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        with caplog.at_level("WARNING"):
            record_lost_at_quit(folder, 3)
    finally:
        folder.chmod(0o700)
    assert read_lost_at_quit(folder) is None
    noted = [r for r in caplog.records if "lost at quit could not be noted" in r.getMessage()]
    assert noted and getattr(noted[0], "extra_fields", {}).get("lost") == 3


def test_an_export_while_a_write_is_kept_holds_that_write(db: Path) -> None:
    """Round 9: the kept writes' table has no id column, and the export asked for one."""
    from tstd.audit_queries import export_rows

    store = busy(AuditStore(db), 50)
    store.record_session_attach("s1", "/ws", 1.0)
    call(store, 1.0)
    with locked(db):
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            call(store, 9.0)
        rows = export_rows(store)
    store.close()
    assert sorted(float(str(row["cost"])) for row in rows) == [1.0, 9.0]
    assert {row["source"] for row in rows} == {"audit.db", "kept audit writes"}


def test_a_quit_that_must_reconnect_under_an_exclusive_lock_fits_the_budget(db: Path) -> None:
    """Round 11: reconnecting while closing waited sqlite3's 5 s, past the budget."""
    store = busy(AuditStore(db), 50)
    store.record_session_attach("s1", "/ws", 1.0)
    with locked(db), pytest.raises(sqlite3.OperationalError):
        call(store, 9.0)  # kept: close tries it again
    store._conn.close()  # the handle is gone: close has to reconnect
    other = sqlite3.connect(db, isolation_level=None)
    other.execute("PRAGMA locking_mode=EXCLUSIVE")
    other.execute("BEGIN EXCLUSIVE")
    try:
        started = time.monotonic()
        store.close()
        took = time.monotonic() - started
    finally:
        other.rollback()
        other.close()
    assert took < SHUTDOWN_BUDGET_SECONDS / 2, took
    assert read_lost_at_quit(db.parent) is not None  # the kept write is counted


def test_a_check_that_meets_a_lock_before_the_chain_begins_says_so(db: Path) -> None:
    """Round 12: verify raised on the lock, and Doctor suggested damage with no count."""
    from tstd.audit_queries import ChainBroken, export_rows

    store = busy(AuditStore(db), 50)
    with locked(db):
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            store.record_session_attach("s1", "/ws", 1.0)  # the first chained write: kept
        report = store.verify_chain()
        row = audit_doctor_row(report)
        with pytest.raises(ChainBroken, match="could not be checked just now"):
            export_rows(store)
    assert report.not_checked is not None and report.waiting == 1
    assert row.status == "fail"
    assert "could not be checked just now" in row.detail and "waiting" in row.detail
    assert "changed" not in row.detail and "damaged" not in (row.fix or "")
    store._land_kept()  # the lock is gone: the check runs
    assert store.verify_chain().not_checked is None
    store.close()
