"""The Audit view's rows: every kind, filters, keyset pages, every file (TD-5421).

Rows are read from the store's own connection, the writes a lock kept,
and every kept (set-aside) file, each named; a file that cannot be read is
named in the error, never skipped; no secret is in any row.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from tests.audit_chain_helpers import fill, kept_files, raw
from tstd.audit import AuditStore, audit_db_path
from tstd.audit_rows import (
    VIEW_TEXT_LIMIT,
    decode_cursor,
    read_all,
    read_page,
)
from tstd.audit_wire import AuditFilters, AuditRow

_FORGE = "CREATE TRIGGER forge AFTER INSERT ON turns BEGIN SELECT 1; END;"
SECRET = "sk-ant-api03-" + "Q" * 40


@pytest.fixture
def store(tmp_path: Path) -> AuditStore:
    s = AuditStore(audit_db_path(tmp_path))
    fill(s)
    return s


def _kinds(rows: list[AuditRow]) -> list[str]:
    return [r.kind for r in rows]


def _walk(store: AuditStore, filters: AuditFilters, size: int) -> list[AuditRow]:
    rows: list[AuditRow] = []
    cursor: str | None = None
    for _ in range(1000):
        page = read_page(store, filters, cursor, size)
        assert len(page.rows) <= size
        rows.extend(page.rows)
        cursor = page.next_cursor
        if cursor is None:
            return rows
    raise AssertionError("paging never ended")


def test_every_kind_reads_as_one_row_with_its_own_fields(store: AuditStore) -> None:
    rows = read_all(store, AuditFilters())
    by_kind = {r.kind: r for r in rows}
    # Steers and questions are not in the view's list; the seven kinds are.
    assert set(by_kind) == {
        "tool_call",
        "approval",
        "decision",
        "judgment",
        "hook_run",
        "network_egress",
        "model_call",
    }
    call = by_kind["tool_call"]
    assert (call.tool, call.decision_class, call.decision) == ("shell", "A", "success")
    assert call.allowed_by == "git log" and call.tool_call_id == "c1"
    # The call's approval, from the approvals table of the same file.
    assert (call.approval_outcome, call.approver_kind, call.approver) == (
        "approved",
        "window",
        None,
    )
    assert call.approval_ts == 1009
    approval = by_kind["approval"]
    assert (approval.decision, approval.approver_kind, approval.tool_call_id) == (
        "approved",
        "window",
        "c1",
    )
    assert approval.summary == "approved from window"
    assert json.loads(str(call.detail["arguments"])) == {"cmd": "git log"}
    assert by_kind["decision"].summary == "read" and by_kind["decision"].decision_class == "B"
    assert by_kind["judgment"].decision == "safe" and by_kind["judgment"].tool == "worker"
    assert by_kind["hook_run"].decision == "ok" and by_kind["hook_run"].tool_call_id == "c1"
    assert by_kind["network_egress"].summary == "example.com:443 allow"
    assert by_kind["model_call"].detail["model"] == "m"
    assert {r.source for r in rows} == {"audit.db"}
    # Newest first.
    assert [r.ts for r in rows] == sorted((r.ts for r in rows), reverse=True)
    store.close()


@pytest.mark.parametrize(
    ("filters", "kinds"),
    [
        (AuditFilters(tool="shell"), ["tool_call"]),
        (AuditFilters(tool="worker"), ["judgment"]),
        (AuditFilters(decision_class="B"), ["decision"]),
        (AuditFilters(decision_class="A"), ["judgment", "tool_call"]),
        (AuditFilters(decision="allow"), ["network_egress"]),
        (AuditFilters(decision="success"), ["tool_call"]),
        (AuditFilters(allowed_by="GIT"), ["tool_call"]),
        (AuditFilters(allowed_by="%"), []),
        (AuditFilters(approver="window"), ["approval", "tool_call"]),
        (AuditFilters(approver="phone"), []),
        (AuditFilters(decision="approved"), ["approval"]),
        (AuditFilters(since=1003, until=1005), ["judgment", "model_call"]),
        (AuditFilters(kinds=["hook_run", "decision"]), ["hook_run", "decision"]),
        (AuditFilters(session_id="nobody"), []),
        (AuditFilters(session_id="s1", tool="shell", decision_class="C"), []),
    ],
)
def test_filters_narrow_by_session_tool_class_decision_approver_and_date(
    store: AuditStore, filters: AuditFilters, kinds: list[str]
) -> None:
    assert _kinds(read_all(store, filters)) == kinds
    store.close()


def test_pages_walk_every_row_once_in_order_and_new_rows_do_not_shift_them(
    store: AuditStore,
) -> None:
    for i in range(20):
        store.append_tool_call("s1", f"x{i}", "read", {}, "A", "success", None, ts=2000 + i % 4)
    everything = read_all(store, AuditFilters())
    first = read_page(store, AuditFilters(), None, 7)
    assert first.next_cursor is not None
    # Rows recorded while someone pages are newer: they never land in a later page.
    store.append_tool_call("s1", "late", "read", {}, "A", "success", None, ts=5000)
    rest = _walk_from(store, first.next_cursor, 7)
    keys = [(r.source, r.kind, r.id) for r in first.rows + rest]
    assert keys == [(r.source, r.kind, r.id) for r in everything]
    assert len(set(keys)) == len(keys)
    store.close()


def _walk_from(store: AuditStore, cursor: str, size: int) -> list[AuditRow]:
    rows: list[AuditRow] = []
    next_cursor: str | None = cursor
    while next_cursor is not None:
        page = read_page(store, AuditFilters(), next_cursor, size)
        rows.extend(page.rows)
        next_cursor = page.next_cursor
    return rows


def test_a_page_size_is_capped_and_the_last_page_has_no_cursor(store: AuditStore) -> None:
    page = read_page(store, AuditFilters(), None, 10_000)
    assert page.next_cursor is None and len(page.rows) == len(read_all(store, AuditFilters()))
    assert len(read_page(store, AuditFilters(), None, 0).rows) == 1
    store.close()


def test_a_cursor_this_module_never_made_is_refused(store: AuditStore) -> None:
    for bad in ("x", "[]", '[1, "a", "nope", 1]', '[true, "a", "decision", 1]'):
        with pytest.raises(ValueError):
            read_page(store, AuditFilters(), bad)
    assert decode_cursor('[1.5,"audit.db","decision",2]') == (1.5, "audit.db", "decision", 2)
    store.close()


def test_pages_span_a_kept_file_and_name_each_rows_file(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    old = AuditStore(db)
    old.append_session("s1", "/ws", 1.0)
    for i in range(3):
        old.append_tool_call("s1", f"old{i}", "write_file", {}, "B", "success", None, ts=100.0)
    old.close()
    raw(db, _FORGE)
    store = AuditStore(db)  # sets the changed file aside and starts a new audit.db
    try:
        (kept,) = kept_files(db)
        store.append_session("s1", "/ws", 1.0)
        for i in range(3):
            store.append_tool_call("s1", f"new{i}", "write_file", {}, "B", "success", None, 100.0)
        filters = AuditFilters(tool="write_file")
        rows = _walk(store, filters, 1)
        assert sorted(r.tool_call_id or "" for r in rows) == [
            "new0",
            "new1",
            "new2",
            "old0",
            "old1",
            "old2",
        ]
        assert {r.source for r in rows} == {"audit.db", kept.name}
        page = read_page(store, filters, None, 2)
        assert set(page.sources) == {"audit.db", kept.name}
        # One time, so the order is file, then id: stable however it is paged.
        assert [(r.source, r.id) for r in rows] == sorted(
            ((r.source, r.id) for r in rows), reverse=True
        )
    finally:
        store.close()


def test_writes_a_lock_kept_in_memory_are_shown(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    store.append_session("s1", "/ws", 1.0)
    store._conn.execute("PRAGMA busy_timeout=50")
    other = sqlite3.connect(db, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(sqlite3.OperationalError):
            store.append_tool_call(
                "s1", "held", "shell", {"cmd": "ls"}, "A", "success", None, 9.0, ["ls"]
            )
        assert len(store._pending) == 1
        # Reading tries to land them first; still locked, they are read from memory.
        rows = read_all(store, AuditFilters(tool="shell"))
        (row,) = rows
        assert row.source == "kept audit writes"
        assert row.allowed_by == "ls" and row.tool_call_id == "held"
    finally:
        other.rollback()
        other.close()
        store.close()


def test_a_kept_file_that_cannot_be_read_is_named_not_skipped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    try:
        store.append_session("s1", "/ws", 1.0)
        bad = tmp_path / "audit.db.tampered-20260101T000000Z"
        bad.write_bytes(b"not a database at all" * 100)
        with caplog.at_level("WARNING", logger="tstd.audit_rows"):
            page = read_page(store, AuditFilters())
        assert page.rows == []
        assert any(bad.name in str(getattr(r, "extra_fields", "")) for r in caplog.records)
    finally:
        store.close()


def test_a_kept_file_with_a_value_no_reader_can_use_is_named(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db = audit_db_path(tmp_path)
    old = AuditStore(db)
    old.append_session("s1", "/ws", 1.0)
    old.append_decision("s1", "A", "what", "why", "abc", ts=5.0)
    old.close()
    raw(db, "DROP TRIGGER IF EXISTS x; UPDATE decisions SET what = x'00ff' WHERE id = 1;" + _FORGE)
    store = AuditStore(db)
    try:
        (kept,) = kept_files(db)
        with caplog.at_level("WARNING", logger="tstd.audit_rows"):
            rows = read_all(store, AuditFilters())
        assert rows == []
        assert any(kept.name in str(getattr(r, "extra_fields", "")) for r in caplog.records)
    finally:
        store.close()


def test_no_secret_is_in_any_row(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    try:
        store.append_session("s1", "/ws", 1.0)
        store.append_tool_call(
            "s1",
            "c1",
            "shell",
            {"cmd": f"curl -H 'x-api-key: {SECRET}'"},
            "B",
            "success",
            None,
            2.0,
        )
        store.append_decision("s1", "B", f"used {SECRET}", f"because {SECRET}", None, ts=3.0)
        store.append_hook_run(
            "s1", "user:pre:1", "user", "pre", f"echo {SECRET}", "c1", "ok", 0, SECRET, "", 1, 4.0
        )
        # A row no TST Desk ever scrubbed: written straight to the file.
        store._conn.commit()
        raw(
            db,
            "INSERT INTO network_egress (session_id, tool_call_id, host, port, address,"
            f" verdict, reason, ts) VALUES ('s1', 'c1', 'h', 1, 'a', 'deny', '{SECRET}', 5.0);",
        )
        page = read_page(store, AuditFilters())
        text = json.dumps([r.model_dump() for r in page.rows])
        assert SECRET not in text
        assert "[REDACTED]" in text
        assert SECRET not in json.dumps([r.model_dump() for r in read_all(store, AuditFilters())])
    finally:
        store.close()


def test_the_view_shortens_long_text_and_the_export_keeps_it_whole(store: AuditStore) -> None:
    long = "a" * (VIEW_TEXT_LIMIT + 50)
    store.append_decision("s1", "A", "w", long, "abc", ts=9000.0)
    (shown,) = read_page(store, AuditFilters(since=9000), None, 5).rows
    assert str(shown.detail["why"]).endswith("(50 more characters)")
    (whole,) = read_all(store, AuditFilters(since=9000))
    assert whole.detail["why"] == long
    store.close()
