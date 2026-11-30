"""The audit export: the filtered rows, headed by the chain check (TD-5421).

Unlike the usage export, a log whose chain fails still exports: the rows
are the evidence, and the header says the check failed and where. Both
formats lead with the check:

- JSONL: the first line is ``{"chain": {...}}``; every later line is a row.
- CSV: the first two lines are a header row and a value row for the check
  (``chain_status``, ``chain_detail``, ...); the third is the rows' header.
  No ``#`` comment line: spreadsheet tools have no comment syntax and
  would show it as data anyway, while two plain rows read as a small table
  above the big one. A program skips two lines (``skiprows=2``).

A CSV cell that a spreadsheet would run as a formula (one starting with
``=``, ``+``, ``-``, ``@``, a tab or a carriage return) is written with a
leading ``'``: an agent's tool arguments are text anyone could have
steered, and opening the export must not run them.

The file is created owner-only (0600) in the daemon's exports folder: its
rows are scrubbed, but they still say what was done on this computer.
"""

from __future__ import annotations

import csv
import dataclasses
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Literal

from .audit_chain import ChainReport
from .audit_doctor import audit_doctor_row, audit_in_memory_row
from .audit_verify import UNANCHORED_WHY
from .audit_wire import ROW_COLUMNS, AuditChainCheck, AuditRow, ChainStatus

ExportFormat = Literal["jsonl", "csv"]
CHAIN_COLUMNS = (
    "chain_status",
    "chain_detail",
    "first_bad",
    "rows_checked",
    "unsigned",
    "unchecked",
    "set_aside",
    "checked_at",
)
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _status(report: ChainReport) -> ChainStatus:
    if report.not_checked is not None:
        return "unchecked"
    bad = report.first_bad
    if bad is not None and bad.why == UNANCHORED_WHY:
        # The keychain could not be read to tell: not shown to be changed.
        return "unchecked"
    if bad is not None or report.set_aside or report.unreadable:
        return "broken"
    if report.unchecked:
        return "unchecked"
    if report.unsigned:
        return "unsigned"
    return "ok"


def chain_check(report: ChainReport) -> AuditChainCheck:
    """What ``report`` found, in Doctor's words, for the view and the export's header.

    Writes waiting or lost say nothing about the rows that are there, so they
    are left to Doctor, as the usage export's gate leaves them.
    """
    rows = dataclasses.replace(report, waiting=0, lost=0, lost_at_quit=None)
    return AuditChainCheck(
        status=_status(rows),
        detail=audit_doctor_row(rows).detail,
        first_bad=rows.first_bad.describe() if rows.first_bad is not None else None,
        rows_checked=rows.rows_checked,
        unsigned=rows.unsigned,
        unchecked=rows.unchecked,
        set_aside=[n.kept_as for n in rows.set_aside if n.kept_as],
        checked_at=_now(),
    )


def in_memory_check(unreadable: list[tuple[str, str]]) -> AuditChainCheck:
    """A run that records in memory has no chain on disk to check: unchecked, as Doctor says."""
    return AuditChainCheck(
        status="unchecked",
        detail=audit_in_memory_row(unreadable).detail,
        checked_at=_now(),
    )


def _record(row: AuditRow) -> dict[str, object]:
    """One row as the export writes it, its time in ISO-8601 UTC."""
    data = row.model_dump()
    data["ts"] = datetime.fromtimestamp(row.ts, tz=UTC).isoformat()
    return {col: data[col] for col in ROW_COLUMNS}


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, dict | list):
        value = json.dumps(value, ensure_ascii=False)
    text = str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


@contextmanager
def _owner_only(path: Path) -> Iterator[IO[str]]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with open(fd, "w", encoding="utf-8", newline="") as f:
        yield f


def write_jsonl_to(out: IO[str], chain: AuditChainCheck, rows: list[AuditRow]) -> int:
    out.write(json.dumps({"chain": chain.model_dump()}, ensure_ascii=False) + "\n")
    for row in rows:
        out.write(json.dumps(_record(row), ensure_ascii=False) + "\n")
    return len(rows)


def write_csv_to(out: IO[str], chain: AuditChainCheck, rows: list[AuditRow]) -> int:
    writer = csv.writer(out)
    check = chain.model_dump()
    writer.writerow(CHAIN_COLUMNS)
    writer.writerow(
        [
            _cell(check["status"]),
            _cell(check["detail"]),
            _cell(check["first_bad"]),
            check["rows_checked"],
            check["unsigned"],
            check["unchecked"],
            _cell("; ".join(check["set_aside"])),
            _cell(check["checked_at"]),
        ]
    )
    writer.writerow(ROW_COLUMNS)
    for row in rows:
        record = _record(row)
        writer.writerow([_cell(record[col]) for col in ROW_COLUMNS])
    return len(rows)


def write_export(
    fmt: ExportFormat, chain: AuditChainCheck, rows: list[AuditRow], path: Path
) -> int:
    """Write the export to ``path``, owner-only. Returns the rows written."""
    write = write_csv_to if fmt == "csv" else write_jsonl_to
    with _owner_only(path) as f:
        return write(f, chain, rows)


def export_path(exports: Path, fmt: ExportFormat) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return exports / f"audit-{stamp}.{fmt}"
