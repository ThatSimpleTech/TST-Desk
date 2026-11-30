"""The audit export: the filtered rows, headed by the chain check (TD-5421).

Unlike the usage export, a log whose chain fails still exports: the rows
are the evidence, and the header says the check failed and where. Both
formats lead with the check:

- JSONL: the first line is ``{"chain": {...}, "integrity": "..."}``; every
  later line is a row.
- CSV: the first two lines are a header row and a value row for the check
  (``chain_status``, ``chain_detail``, ..., ``integrity``); the third is the
  rows' header.
  No ``#`` comment line: spreadsheet tools have no comment syntax and
  would show it as data anyway, while two plain rows read as a small table
  above the big one. A program skips two lines (``skiprows=2``).

A CSV cell that a spreadsheet would run as a formula (one starting with
``=``, ``+``, ``-``, ``@``, a tab or a carriage return) is written with a
leading ``'``: an agent's tool arguments are text anyone could have
steered, and opening the export must not run them.

The file is created owner-only (0600) in the daemon's exports folder, under
a name no other export has, never over a file already there: its rows are
scrubbed, but they still say what was done on this computer. Every text in
it, the header's included, is scrubbed as it is written: the file never
passes the wire's scrub.

The header names the files the rows came from that were chain-checked
(``checked_sources``: audit.db, the log TST Desk records in) and those that
were not (``unchecked_sources``: a kept file, writes kept in memory, audit.db
read from disk by a run in memory). With any of the second, the status is
never ``ok``.

``integrity`` is the line the usage export carries too
(:mod:`tstd.audit_integrity`): ``integrity: verified``, ``integrity: not
verified, key store unavailable since <time>`` and the like, or
``integrity: broken``.
"""

from __future__ import annotations

import csv
import dataclasses
import json
import os
import secrets
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Literal, cast

from .audit_chain import ChainReport
from .audit_doctor import audit_doctor_row, audit_in_memory_row
from .audit_integrity import Integrity, downgraded
from .audit_tamper import TamperNote
from .audit_verify import UNANCHORED_WHY
from .audit_wire import ROW_COLUMNS, AuditChainCheck, AuditRow, ChainStatus
from .logging import redact_structure

ExportFormat = Literal["jsonl", "csv"]
CHAIN_COLUMNS = (
    "chain_status",
    "chain_detail",
    "first_bad",
    "rows_checked",
    "unsigned",
    "unchecked",
    "set_aside",
    "checked_sources",
    "unchecked_sources",
    "checked_at",
    "integrity",
)
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _set_aside_broken(notes: Sequence[TamperNote]) -> bool:
    """A set-aside log makes the check broken, but not an honest switch's folder-key log."""
    return any(not n.folder_key or n.breaks for n in notes)


def _status(report: ChainReport) -> ChainStatus:
    """The documented order: a changed or set-aside log is broken before anything else."""
    bad = report.first_bad
    unanchored = bad is not None and bad.why == UNANCHORED_WHY
    broken = _set_aside_broken(report.set_aside)
    if (bad is not None and not unanchored) or broken or report.unreadable:
        return "broken"
    if report.not_checked is not None or unanchored or report.unchecked:
        # Not checked just now, or the keychain could not be read to tell:
        # not shown to be changed.
        return "unchecked"
    if report.unsigned:
        return "unsigned"
    return "ok"


def _unchecked_text(names: list[str], notes: Sequence[TamperNote]) -> str:
    """Why rows read from ``names`` are not vouched for; a folder-key log's recorded result."""
    results = {n.kept_as: n.result for n in notes if n.folder_key}
    plain = [n for n in names if n not in results]
    parts: list[str] = []
    if plain:
        parts.append(
            f"The rows read from {', '.join(plain)} are not chain-checked: only the log TST "
            "Desk records in now is, so they cannot be vouched for."
        )
    parts += [
        f"The rows read from {n} were checked when the audit key moved to the OS keychain, "
        f"not here: {results[n]}."
        for n in names
        if n in results
    ]
    return " ".join(parts)


def _with_sources(
    check: AuditChainCheck,
    sources: Sequence[str],
    checked: str | None,
    notes: Sequence[TamperNote] = (),
) -> AuditChainCheck:
    """``check``, naming the files it covers; never ``ok`` with rows from one it does not.

    A kept file, writes kept in memory, and audit.db read from disk by a run
    in memory are read but never checked (review round 1 of TD-5421).
    """
    done = [s for s in sources if s == checked]
    not_done = [s for s in sources if s != checked]
    if not not_done:
        return check.model_copy(update={"checked_sources": done})
    status: ChainStatus = "unchecked" if check.status in ("ok", "unsigned") else check.status
    return check.model_copy(
        update={
            "status": status,
            "detail": f"{check.detail.rstrip('.')}. {_unchecked_text(not_done, notes)}",
            "checked_sources": done,
            "unchecked_sources": not_done,
        }
    )


def chain_check(
    report: ChainReport, sources: Sequence[str] = (), checked: str | None = "audit.db"
) -> AuditChainCheck:
    """What ``report`` found, in Doctor's words, for the view and the export's header.

    ``sources`` are the files the rows were read from; ``checked`` is the one
    ``report`` checked. Writes waiting or lost say nothing about the rows that
    are there, so they are left to Doctor, as the usage export's gate leaves them.
    """
    rows = dataclasses.replace(report, waiting=0, lost=0, lost_at_quit=None)
    check = AuditChainCheck(
        status=_status(rows),
        detail=audit_doctor_row(rows).detail,
        first_bad=rows.first_bad.describe() if rows.first_bad is not None else None,
        rows_checked=rows.rows_checked,
        unsigned=rows.unsigned,
        unchecked=rows.unchecked,
        set_aside=[n.kept_as for n in rows.set_aside if n.kept_as],
        checked_at=_now(),
    )
    return _with_sources(check, sources, checked, rows.set_aside)


def in_memory_check(
    unreadable: list[tuple[str, str]],
    sources: Sequence[str] = (),
    set_aside: tuple[TamperNote, ...] = (),
) -> AuditChainCheck:
    """A run that records in memory has no chain on disk to check: unchecked, as Doctor says.

    Broken, as :func:`_status` orders it, when the note names a set-aside or
    a file cannot be read: a run in memory does not hide them (TD-5421,
    review round 2).
    """
    status: ChainStatus = "broken" if _set_aside_broken(set_aside) or unreadable else "unchecked"
    check = AuditChainCheck(
        status=status,
        detail=audit_in_memory_row(unreadable, None, set_aside).detail,
        set_aside=[n.kept_as for n in set_aside if n.kept_as],
        checked_at=_now(),
    )
    return _with_sources(check, sources, None, set_aside)


def integrity_line(
    check: AuditChainCheck, verdict: Integrity, notes: Sequence[TamperNote] = ()
) -> str:
    """``verdict``'s line, never "verified" with rows from a file no check covers."""
    return downgraded(verdict.text, check.unchecked_sources, notes)


def _record(row: AuditRow) -> dict[str, Any]:
    """One row as the export writes it, its times in ISO-8601 UTC, every text scrubbed."""
    data = row.model_dump()
    data["ts"] = datetime.fromtimestamp(row.ts, tz=UTC).isoformat()
    if row.approval_ts is not None:
        data["approval_ts"] = datetime.fromtimestamp(row.approval_ts, tz=UTC).isoformat()
    # The rows were scrubbed when read; the file bypasses the wire's scrub,
    # so every text in it is scrubbed here too (review round 1).
    return cast("dict[str, Any]", redact_structure({col: data[col] for col in ROW_COLUMNS}))


def _header(chain: AuditChainCheck) -> dict[str, Any]:
    """The chain check as written: its detail, first bad row and file names scrubbed."""
    return cast("dict[str, Any]", redact_structure(chain.model_dump()))


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, dict | list):
        value = json.dumps(value, ensure_ascii=False)
    text = str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


@contextmanager
def _owner_only(path: Path) -> Iterator[IO[str]]:
    """A new file, owner-only: one already there is never written over (review round 1)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open(fd, "w", encoding="utf-8", newline="") as f:
        yield f


def write_jsonl_to(
    out: IO[str], chain: AuditChainCheck, rows: list[AuditRow], integrity: str
) -> int:
    head = {"chain": _header(chain), "integrity": integrity}
    out.write(json.dumps(head, ensure_ascii=False) + "\n")
    for row in rows:
        out.write(json.dumps(_record(row), ensure_ascii=False) + "\n")
    return len(rows)


def write_csv_to(out: IO[str], chain: AuditChainCheck, rows: list[AuditRow], integrity: str) -> int:
    writer = csv.writer(out)
    check = _header(chain)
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
            _cell("; ".join(check["checked_sources"])),
            _cell("; ".join(check["unchecked_sources"])),
            _cell(check["checked_at"]),
            _cell(integrity),
        ]
    )
    writer.writerow(ROW_COLUMNS)
    for row in rows:
        record = _record(row)
        writer.writerow([_cell(record[col]) for col in ROW_COLUMNS])
    return len(rows)


def write_export(
    fmt: ExportFormat, chain: AuditChainCheck, rows: list[AuditRow], path: Path, integrity: str
) -> int:
    """Write the export to ``path``, owner-only. Returns the rows written."""
    write = write_csv_to if fmt == "csv" else write_jsonl_to
    with _owner_only(path) as f:
        return write(f, chain, rows, integrity)


def export_path(exports: Path, fmt: ExportFormat) -> Path:
    """A name no other export has: two in the same second each get their own file (round 1)."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return exports / f"audit-{stamp}-{secrets.token_hex(4)}.{fmt}"
