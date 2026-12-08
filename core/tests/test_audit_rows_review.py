"""The Audit view and export, review round 1 of TD-5421.

Each test names the finding it covers. A kept file is not chain-checked, so
everything the view reads from one is checked before a filter runs; the
export says which files were chain-checked; nothing a file says reaches an
error, the export or the CLI unscrubbed; and a page never repeats a row a
lock kept once it lands.
"""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import stat
import sys
from pathlib import Path

import pytest

from tests.audit_chain_helpers import add_column, kept_files, raw
from tstd.audit import MIGRATIONS, AuditStore, audit_db_path
from tstd.audit_chain import BadRow, ChainReport
from tstd.audit_conn import said
from tstd.audit_export import chain_check, export_path, write_export
from tstd.audit_rows import read_all, read_found, read_page
from tstd.audit_rows_check import table_since
from tstd.audit_tamper import NOTE_FILE, TamperNote
from tstd.audit_verify import UNANCHORED_WHY
from tstd.audit_wire import AuditChainCheck, AuditFilters

_FORGE = "CREATE TRIGGER forge AFTER INSERT ON turns BEGIN SELECT 1; END;"
TOKEN = "ghp_" + "A" * 36
SECRET = "sk-ant-api03-" + "Q" * 40


def _kept(tmp_path: Path, edit: str = "", rows: int = 3) -> tuple[AuditStore, Path]:
    """A folder whose first audit.db was set aside after ``edit``; the note deleted."""
    db = audit_db_path(tmp_path)
    old = AuditStore(db)
    old.append_session("s1", "/ws", 1.0)
    for i in range(rows):
        old.append_tool_call("s1", f"old{i}", "shell", {}, "B", "success", None, ts=100.0 + i)
    old.close()
    raw(db, edit + _FORGE)
    store = AuditStore(db)
    (kept,) = kept_files(db)
    # Doctor advises deleting the note once dealt with.
    (tmp_path / NOTE_FILE).unlink()
    return store, kept


# ── Finding 1: a value the filters would drop is an error, not an omission ──


@pytest.mark.parametrize(
    ("edit", "filters"),
    [
        ("UPDATE tool_calls SET ts = 'x' WHERE id = 1;", AuditFilters(until=10_000)),
        ("UPDATE tool_calls SET ts = 'x' WHERE id = 1;", AuditFilters(since=0)),
        (
            "UPDATE tool_calls SET session_id = CAST('s1' AS BLOB) WHERE id = 1;",
            AuditFilters(session_id="s1"),
        ),
        ("UPDATE tool_calls SET name = x'00ff' WHERE id = 1;", AuditFilters(tool="shell")),
    ],
)
def test_a_kept_value_a_filter_would_drop_names_the_file(
    tmp_path: Path, edit: str, filters: AuditFilters, caplog: pytest.LogCaptureFixture
) -> None:
    store, kept = _kept(tmp_path, edit)
    try:
        with caplog.at_level("WARNING", logger="tstd.audit_rows"):
            assert read_page(store, filters).rows == []
            assert read_all(store, filters) == []
        assert any(kept.name in str(getattr(r, "extra_fields", "")) for r in caplog.records)
    finally:
        store.close()


# ── Finding 2: only a table an older schema lacks may be absent ──


@pytest.mark.parametrize(
    "edit",
    [
        "ALTER TABLE tool_calls RENAME TO tool_calls_gone;",
        "ALTER TABLE tool_calls RENAME TO tc; CREATE VIEW tool_calls AS SELECT * FROM tc;",
        "DROP TABLE hook_runs;",
    ],
)
def test_a_kept_table_gone_from_a_file_new_enough_to_have_it_names_the_file(
    tmp_path: Path, edit: str, caplog: pytest.LogCaptureFixture
) -> None:
    store, kept = _kept(tmp_path, edit)
    try:
        with caplog.at_level("WARNING", logger="tstd.audit_rows"):
            assert read_page(store, AuditFilters()).rows == []
        logged = " ".join(str(getattr(r, "extra_fields", "")) for r in caplog.records)
        assert kept.name in logged
        assert "missing or is not a table" in logged
    finally:
        store.close()


def test_an_older_kept_file_without_a_later_table_is_read(tmp_path: Path) -> None:
    # Schema v3: no allowed_calls (v4), hook_runs (v7) or network_egress (v8).
    old = tmp_path / "audit.db.damaged-20260101T000000Z"
    conn = sqlite3.connect(old)
    AuditStore._migrate(conn, MIGRATIONS[:3])
    conn.execute("INSERT INTO sessions VALUES ('s1', '/ws', 1.0)")
    conn.execute(
        "INSERT INTO tool_calls (session_id, tool_call_id, name, arguments, decision_class,"
        " status, ts) VALUES ('s1', 'c0', 'shell', '{}', 'A', 'success', 5.0)"
    )
    conn.commit()
    conn.close()
    assert table_since()["hook_runs"] == 7 and table_since()["allowed_calls"] == 4
    store = AuditStore(audit_db_path(tmp_path))
    try:
        rows = read_all(store, AuditFilters())
        assert [(r.source, r.tool_call_id) for r in rows] == [(old.name, "c0")]
    finally:
        store.close()


# ── Finding 3: the header names what was and was not chain-checked ──


def test_rows_from_a_kept_file_are_never_called_intact(tmp_path: Path) -> None:
    store, kept = _kept(tmp_path)
    try:
        store.append_session("s1", "/ws", 1.0)
        store.append_tool_call("s1", "new", "shell", {}, "B", "success", None, ts=200.0)
        found = read_found(store, AuditFilters())
        # A forged row in a kept file reads like any other: it is not checked.
        assert {r.source for r in found.rows} == {"audit.db", kept.name}
        check = chain_check(store.verify_chain(), found.sources, "audit.db")
    finally:
        store.close()
    assert check.status == "unchecked"
    assert check.checked_sources == ["audit.db"]
    assert check.unchecked_sources == [kept.name]
    assert kept.name in check.detail and "not chain-checked" in check.detail
    path = tmp_path / "out.csv"
    write_export("csv", check, found.rows, path)
    lines = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8"))))
    header = dict(zip(lines[0], lines[1], strict=True))
    assert header["chain_status"] == "unchecked"
    assert header["checked_sources"] == "audit.db"
    assert header["unchecked_sources"] == kept.name


def test_writes_kept_in_memory_are_named_as_not_checked() -> None:
    report = ChainReport(5, None, 0, None, 0, "keychain")
    check = chain_check(report, ["audit.db", "kept audit writes"], "audit.db")
    assert check.status == "unchecked" and check.unchecked_sources == ["kept audit writes"]
    alone = chain_check(report, ["audit.db"], "audit.db")
    assert alone.status == "ok" and alone.unchecked_sources == []


# ── Finding 4: the header's status follows the documented order ──


def test_a_set_aside_or_unreadable_file_is_broken_before_an_unanchored_marker() -> None:
    unanchored = BadRow("turns", None, UNANCHORED_WHY)
    noted = ChainReport(
        0, unanchored, 0, None, 0, "none", set_aside=(TamperNote("audit.db.tampered-x", "w", "t"),)
    )
    assert chain_check(noted, ["audit.db"]).status == "broken"
    unreadable = ChainReport(0, unanchored, 0, None, 0, "none", unreadable=(("f", "bad"),))
    assert chain_check(unreadable, ["audit.db"]).status == "broken"
    alone = ChainReport(0, unanchored, 0, None, 0, "none")
    assert chain_check(alone, ["audit.db"]).status == "unchecked"


# ── Finding 5: a column that hides the real row number ──


@pytest.mark.parametrize("name", ["rowid", "oid"])
def test_a_kept_table_with_an_added_rowid_column_names_the_file(
    tmp_path: Path, name: str, caplog: pytest.LogCaptureFixture
) -> None:
    db = audit_db_path(tmp_path)
    old = AuditStore(db)
    old.append_session("s1", "/ws", 1.0)
    for i in range(6):
        old.append_tool_call("s1", f"c{i}", "shell", {}, "B", "success", None, ts=100.0)
    old.close()
    add_column(db, "tool_calls", f"{name} INTEGER DEFAULT 1", rebuild=True)
    store = AuditStore(db)
    try:
        (kept,) = kept_files(db)
        with caplog.at_level("WARNING", logger="tstd.audit_rows"):
            assert read_page(store, AuditFilters(kinds=["tool_call"]), None, 3).rows == []
        logged = " ".join(str(getattr(r, "extra_fields", "")) for r in caplog.records)
        assert kept.name in logged
        assert "hides the real row numbers" in logged
    finally:
        store.close()


# ── Finding 6: scrubbed before it is cut ──


def test_said_scrubs_a_token_before_it_cuts_the_text() -> None:
    text = "Could not decode to UTF-8 column 'what' with text '" + "x" * 50 + TOKEN + "�'"
    shown = said(sqlite3.OperationalError(text))
    assert "ghp_" not in shown and len(shown) <= 120


def test_a_kept_files_decode_error_never_carries_part_of_a_token(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db = audit_db_path(tmp_path)
    old = AuditStore(db)
    old.append_session("s1", "/ws", 1.0)
    old.append_decision("s1", "A", "what", "why", "abc", ts=5.0)
    old.close()
    bad = ("x" * 50 + TOKEN).encode().hex() + "ff"
    raw(db, f"UPDATE decisions SET what = CAST(x'{bad}' AS TEXT) WHERE id = 1;" + _FORGE)
    store = AuditStore(db)
    try:
        with caplog.at_level("WARNING", logger="tstd.audit_rows"):
            assert read_all(store, AuditFilters()) == []
        logged = " ".join(f"{r.message} {getattr(r, 'extra_fields', '')}" for r in caplog.records)
        assert "ghp_" not in logged
    finally:
        store.close()


# ── Finding 7: every text the export file holds is scrubbed ──


@pytest.mark.parametrize("fmt", ["jsonl", "csv"])
def test_the_export_header_is_scrubbed(tmp_path: Path, fmt: str) -> None:
    chain = AuditChainCheck(
        status="broken",
        detail=f"The audit log was changed: {SECRET}",
        first_bad=f"tool_calls row 3: {SECRET}",
        set_aside=[f"audit.db.tampered-{TOKEN}"],
        unchecked_sources=[f"audit.db.tampered-{TOKEN}"],
        checked_at="2026-11-30T09:00:00+00:00",
    )
    path = tmp_path / f"x.{fmt}"
    write_export("csv" if fmt == "csv" else "jsonl", chain, [], path)
    text = path.read_text(encoding="utf-8")
    assert SECRET not in text and TOKEN not in text
    assert "[REDACTED]" in text


def test_a_kept_file_named_with_a_token_is_scrubbed_in_every_row(tmp_path: Path) -> None:
    store, kept = _kept(tmp_path)
    try:
        named = kept.with_name(f"audit.db.tampered-{TOKEN}")
        kept.rename(named)
        rows = read_all(store, AuditFilters())
        text = json.dumps([r.model_dump() for r in rows])
        assert TOKEN not in text and rows
    finally:
        store.close()


def test_the_cli_says_the_chain_check_scrubbed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse
    import asyncio

    from tstd import cli_audit

    source = tmp_path / "export.jsonl"
    source.write_text("{}\n", encoding="utf-8")
    event = {
        "type": "audit_exported",
        "path": str(source),
        "rows": 1,
        "chain": {"status": "broken", "detail": f"changed: {SECRET}"},
    }

    async def recv(_ws: object, _wait: float) -> dict[str, object]:
        return event

    async def send(_ws: object, _frame: object) -> None:
        return None

    args = argparse.Namespace(output=tmp_path / "o.jsonl", format="jsonl")
    for attr in (
        "since",
        "until",
        "session",
        "tool",
        "decision_class",
        "decision",
        "approver",
        "allowed_by",
    ):
        setattr(args, attr, None)
    old = cli_audit._recv_event, cli_audit._send
    cli_audit._recv_event, cli_audit._send = recv, send  # type: ignore[assignment]
    try:
        assert asyncio.run(cli_audit._export(object(), args)) == 0
    finally:
        cli_audit._recv_event, cli_audit._send = old
    err = capsys.readouterr().err
    assert SECRET not in err and "[REDACTED]" in err


# ── Finding 8: a kept write landing between pages keeps its place ──


def test_a_kept_write_landing_between_pages_is_shown_once(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    store.append_session("s1", "/ws", 1.0)
    for name in ("a", "b"):
        store.append_tool_call("s1", name, "shell", {}, "A", "success", None, ts=10.0)
    store._conn.execute("PRAGMA busy_timeout=50")
    other = sqlite3.connect(db, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        for name in ("k1", "k2"):
            with pytest.raises(sqlite3.OperationalError):
                store.append_tool_call("s1", name, "shell", {}, "A", "success", None, ts=10.0)
        first = read_page(store, AuditFilters(), None, 2)
        assert [r.tool_call_id for r in first.rows] == ["k2", "k1"]
        assert {r.source for r in first.rows} == {"kept audit writes"}
    finally:
        other.rollback()
        other.close()
    try:
        assert first.next_cursor is not None
        # The next read lands them in audit.db first, at the numbers they sorted by.
        second = read_page(store, AuditFilters(), first.next_cursor, 2)
        assert len(store._pending) == 0
        shown = [r.tool_call_id for r in first.rows + second.rows]
        assert shown == ["k2", "k1", "b", "a"]
        assert second.next_cursor is None
    finally:
        store.close()


# ── Finding 12: -o is owner-only, even over a file already there ──


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_the_cli_output_over_an_existing_file_is_made_owner_only(tmp_path: Path) -> None:
    from tstd.cli_audit import _copy

    source = tmp_path / "export.jsonl"
    source.write_text('{"chain": {}}\n', encoding="utf-8")
    out = tmp_path / "out.jsonl"
    out.write_text("old", encoding="utf-8")
    os.chmod(out, 0o644)
    _copy(source, out)
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert out.read_text(encoding="utf-8") == '{"chain": {}}\n'


# ── Finding 13: each export has a file of its own ──


def test_two_exports_in_the_same_second_never_share_a_file(tmp_path: Path) -> None:
    names = {export_path(tmp_path, "jsonl") for _ in range(50)}
    assert len(names) == 50
    chain = AuditChainCheck(status="ok", detail="d", checked_at="t")
    path = export_path(tmp_path, "jsonl")
    write_export("jsonl", chain, [], path)
    with pytest.raises(FileExistsError):
        write_export("jsonl", chain, [], path)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX device")
def test_cli_export_to_a_device_leaves_its_mode_alone(tmp_path: Path) -> None:
    """Round 5: -o /dev/null failed on fchmod, and as root would make it 0600."""
    from tstd.cli_audit import _copy

    source = tmp_path / "audit-1.jsonl"
    source.write_text('{"chain": {}}\n')
    before = stat.S_IMODE(os.stat("/dev/null").st_mode)
    _copy(source, Path("/dev/null"))  # raised "Operation not permitted" before
    assert stat.S_IMODE(os.stat("/dev/null").st_mode) == before
