"""The audit export's header carries the chain check, and a broken chain still exports (TD-5421).

JSONL leads with one ``{"chain": ...}`` object; CSV with a header row and a
value row for the check, then the rows' own header. A cell a spreadsheet
would run as a formula is written as text, and the file is owner-only.
"""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

from tests.audit_chain_helpers import fill
from tstd.audit import AuditStore, audit_db_path
from tstd.audit_chain import BadRow, ChainReport
from tstd.audit_export import (
    CHAIN_COLUMNS,
    chain_check,
    in_memory_check,
    integrity_line,
    write_export,
)
from tstd.audit_integrity import of_report
from tstd.audit_rows import read_all
from tstd.audit_verify import UNANCHORED_WHY
from tstd.audit_wire import ROW_COLUMNS, AuditFilters


def _store(tmp_path: Path) -> AuditStore:
    store = AuditStore(audit_db_path(tmp_path))
    fill(store)
    return store


def _break(db: Path) -> None:
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE tool_calls SET name = 'quietly-renamed' WHERE id = 1")
        conn.commit()
    finally:
        conn.close()


def _export(tmp_path: Path, store: AuditStore, fmt: str) -> tuple[Path, int]:
    report = store.verify_chain()
    chain = chain_check(report)
    rows = read_all(store, AuditFilters())
    path = tmp_path / "exports" / f"audit.{fmt}"
    line = integrity_line(chain, of_report(report))
    return path, write_export("csv" if fmt == "csv" else "jsonl", chain, rows, path, line)


def test_jsonl_leads_with_the_chain_check_of_an_intact_log(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        path, count = _export(tmp_path, store, "jsonl")
    finally:
        store.close()
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    head, rows = lines[0], lines[1:]
    assert set(head) == {"chain", "integrity"}
    assert head["chain"]["status"] == "ok" and head["chain"]["first_bad"] is None
    assert head["chain"]["rows_checked"] > 0 and "intact" in head["chain"]["detail"]
    assert count == len(rows) == 7
    assert all(list(r) == list(ROW_COLUMNS) for r in rows)
    assert rows[0]["ts"].endswith("+00:00")


def test_a_broken_chain_still_exports_and_its_header_names_the_first_bad_row(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    try:
        _break(store.db_path)
        path, count = _export(tmp_path, store, "jsonl")
        csv_path, csv_count = _export(tmp_path, store, "csv")
    finally:
        store.close()
    lines = path.read_text(encoding="utf-8").splitlines()
    chain = json.loads(lines[0])["chain"]
    assert chain["status"] == "broken"
    assert chain["first_bad"] == "tool_calls row 1: was changed after it was written"
    assert chain["first_bad"] in chain["detail"]
    # The changed row is exported as it now reads: it is the evidence.
    assert count == csv_count == 7
    assert any(json.loads(line).get("tool") == "quietly-renamed" for line in lines[1:])
    with csv_path.open(newline="", encoding="utf-8") as f:
        table = list(csv.reader(f))
    assert table[0] == list(CHAIN_COLUMNS)
    assert table[1][0] == "broken" and table[1][2] == chain["first_bad"]
    assert table[2] == list(ROW_COLUMNS)
    assert len(table) == 3 + 7


def test_csv_reads_as_a_table_after_two_lines(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        path, _ = _export(tmp_path, store, "csv")
    finally:
        store.close()
    text = path.read_text(encoding="utf-8")
    head = list(csv.DictReader(io.StringIO(text)))
    assert head[0]["chain_status"] == "ok"
    rows = list(csv.DictReader(io.StringIO("\n".join(text.splitlines()[2:]))))
    assert {r["kind"] for r in rows} >= {"tool_call", "model_call"}
    call = next(r for r in rows if r["kind"] == "tool_call")
    assert json.loads(call["detail"])["result_hash"]


def test_a_cell_a_spreadsheet_would_run_is_written_as_text(tmp_path: Path) -> None:
    store = AuditStore(audit_db_path(tmp_path))
    try:
        store.append_session("s1", "/ws", 1.0)
        store.append_decision("s1", "A", '=HYPERLINK("http://x","y")', "@SUM(1)", "c", ts=2.0)
        path, _ = _export(tmp_path, store, "csv")
    finally:
        store.close()
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))[3:]
    (decision,) = rows
    assert decision[ROW_COLUMNS.index("summary")] == '\'=HYPERLINK("http://x","y")'
    assert not any(cell.startswith(("=", "+", "@")) for cell in decision)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_the_export_file_is_owner_only(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        path, _ = _export(tmp_path, store, "jsonl")
    finally:
        store.close()
    assert os.stat(path).st_mode & 0o777 == 0o600


def _report(**kw: object) -> ChainReport:
    base: dict[str, object] = {
        "rows_checked": 5,
        "first_bad": None,
        "unsigned": 0,
        "unsigned_since": None,
        "unchecked": 0,
        "key_source": "keychain",
    }
    return ChainReport(**{**base, **kw})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("report", "status"),
    [
        (_report(), "ok"),
        (_report(unsigned=2, unsigned_since=1.0), "unsigned"),
        (_report(unchecked=3), "unchecked"),
        (_report(not_checked="database is locked"), "unchecked"),
        (_report(first_bad=BadRow("turns", 2, "was changed after it was written")), "broken"),
        (_report(first_bad=BadRow("turns", None, UNANCHORED_WHY)), "unchecked"),
        (_report(waiting=3, lost=1), "ok"),
    ],
)
def test_the_check_reads_as_ok_broken_unsigned_or_unchecked(
    report: ChainReport, status: str
) -> None:
    assert chain_check(report).status == status


def test_a_run_whose_log_is_in_memory_is_unchecked() -> None:
    check = in_memory_check([])
    assert check.status == "unchecked" and "in memory" in check.detail
