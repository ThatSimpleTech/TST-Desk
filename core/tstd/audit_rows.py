"""The audit rows the Audit view and its export show, read-only (TD-5421).

Tool calls (with the allow list entries that let one run unasked),
decisions, judgments, hook runs, network egress and model calls, all in one
flat shape (:class:`tstd.audit_wire.AuditRow`), filtered and paged.

Read the way spend is (:func:`tstd.audit_spend.sources`): the store's own
connection, the writes a lock kept in memory, audit.db read-only when this
run records in memory, and every kept (set-aside) file of the folder,
opened read-only and checked by ``check_values``. Each row names its file.
A file that cannot be read raises :class:`AuditUnreadable` naming it: a
short list would hide rows, which in an audit log is the one thing it must
not do. Nothing is written, migrated or created.

Pages are keyset pages, newest first, ordered by (time, file, kind, id):
a cursor names the last row shown, so rows recorded while someone pages
never shift a page or show twice.

Every text value is scrubbed again on the way out (AGENTS §2.2): the store
scrubbed it when it was written, but a kept file was not necessarily
written by TST Desk, and a pattern added since then protects old rows too.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .audit_conn import said
from .audit_rows_check import LAST_TS, check_values, present_tables
from .audit_schema import DATA_COLUMNS
from .audit_spend import KEPT_SOURCE, Failure, sources
from .audit_wire import (
    AUDIT_KINDS,
    MAX_PAGE_SIZE,
    AuditFilters,
    AuditKind,
    AuditRow,
    DetailValue,
)
from .logging import redact_secrets

if TYPE_CHECKING:
    from .audit_guard import GuardedStore

#: The longest text value a page shows; the export carries it whole.
VIEW_TEXT_LIMIT = 2000
#: (time, file, kind, id): the order rows are shown in, newest first.
Key = tuple[float, str, str, int]


class AuditUnreadable(sqlite3.DatabaseError):
    """``names`` are the files of the data folder whose audit rows could not be read."""

    def __init__(self, failures: list[Failure]) -> None:
        self.failures = tuple(failures)
        self.names = tuple(dict.fromkeys(name for name, _ in failures))
        said_all = "; ".join(f"{name}: {error}" for name, error in failures)
        super().__init__(
            f"{', '.join(self.names)} in the data folder could not be read, "
            f"so the audit rows would be incomplete: {said_all}"
        )


@dataclass(frozen=True)
class _Kind:
    """How one table reads as audit rows."""

    kind: AuditKind
    table: str
    #: The shared fields this table has, as a column of it; absent ones are NULL.
    fields: Mapping[str, str]
    summary: Callable[[Mapping[str, Any]], str]
    #: Other tables this kind's rows read from, by its rowid.
    joined: tuple[str, ...] = ()

    @property
    def detail(self) -> tuple[str, ...]:
        """The table's other columns, shown in ``detail``; a new column shows up there."""
        shared = {"session_id", "ts", *self.fields.values()}
        return tuple(c for c in DATA_COLUMNS[self.table] if c not in shared)


def _text(value: Any) -> str:
    return "" if value is None else str(value)


_KINDS: dict[AuditKind, _Kind] = {
    k.kind: k
    for k in (
        _Kind(
            "tool_call",
            "tool_calls",
            {
                "tool": "name",
                "decision_class": "decision_class",
                "decision": "status",
                "tool_call_id": "tool_call_id",
            },
            lambda r: f"{_text(r['tool'])} ({_text(r['decision'])})",
            ("allowed_calls",),
        ),
        _Kind(
            "decision",
            "decisions",
            {"decision_class": "decision_class"},
            lambda r: _text(r["what"]),
        ),
        _Kind(
            "judgment",
            "judgments",
            {"tool": "connector", "decision_class": "decision_class", "decision": "label"},
            lambda r: f"{_text(r['tool'])}: {_text(r['decision']) or 'no label'}",
        ),
        _Kind(
            "hook_run",
            "hook_runs",
            {"decision": "result", "tool_call_id": "tool_call_id"},
            lambda r: f"{_text(r['event'])} hook {_text(r['hook_id'])}: {_text(r['decision'])}",
        ),
        _Kind(
            "network_egress",
            "network_egress",
            {"decision": "verdict", "tool_call_id": "tool_call_id"},
            lambda r: f"{_text(r['host'])}:{_text(r['port'])} {_text(r['decision'])}",
        ),
        _Kind(
            "model_call",
            "model_calls",
            {},
            lambda r: f"{_text(r['model'])} ({_text(r['tier'])})",
        ),
    )
}
_SHARED = ("tool", "decision_class", "decision", "approver", "tool_call_id")
#: The joined tables, and their columns the filters match as text.
_JOINED: dict[str, tuple[str, ...]] = {"allowed_calls": ("allowed_by",)}


def encode_cursor(key: Key) -> str:
    """The opaque cursor a client sends back for the next page."""
    return json.dumps(list(key), separators=(",", ":"))


def decode_cursor(cursor: str) -> Key:
    """The key a cursor names. ValueError for one this module never made."""
    try:
        ts, source, kind, rowid = json.loads(cursor)
    except (TypeError, ValueError) as exc:
        raise ValueError("the page cursor is not one this daemon made") from exc
    if not (
        isinstance(ts, int | float)
        and not isinstance(ts, bool)
        and isinstance(source, str)
        and kind in AUDIT_KINDS
        and isinstance(rowid, int)
        and not isinstance(rowid, bool)
    ):
        raise ValueError("the page cursor is not one this daemon made")
    return float(ts), source, kind, rowid


def _approver_sql(tables: set[str]) -> str:
    # allowed_calls came in schema v4: an older kept file has none.
    if "allowed_calls" not in tables:
        return "NULL"
    return "(SELECT allowed_by FROM allowed_calls WHERE tool_call = t.rowid)"


def _field_sql(spec: _Kind, name: str, tables: set[str]) -> str:
    if name == "approver":
        return _approver_sql(tables) if spec.kind == "tool_call" else "NULL"
    column = spec.fields.get(name)
    return f"t.{column}" if column is not None else "NULL"


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _where(
    spec: _Kind, filters: AuditFilters, tables: set[str]
) -> tuple[list[str], list[Any]] | None:
    """The filter's clauses on this table; None when this kind cannot match."""
    clauses: list[str] = []
    params: list[Any] = []
    exact = {
        "session_id": filters.session_id,
        "tool": filters.tool,
        "decision_class": filters.decision_class,
        "decision": filters.decision,
    }
    for name, value in exact.items():
        if value is None:
            continue
        sql = "t.session_id" if name == "session_id" else _field_sql(spec, name, tables)
        if sql == "NULL":
            return None
        clauses.append(f"{sql} = ?")
        params.append(value)
    if filters.approver:
        sql = _field_sql(spec, "approver", tables)
        if sql == "NULL":
            return None
        clauses.append(f"{sql} LIKE ? ESCAPE '\\'")
        params.append(_like(filters.approver))
    if filters.since is not None:
        clauses.append("t.ts >= ?")
        params.append(filters.since)
    if filters.until is not None:
        clauses.append("t.ts < ?")
        params.append(filters.until)
    return clauses, params


def _order_name(source: str) -> str:
    """The file a source's rows sort as.

    Writes a lock kept sort as audit.db, at the row numbers they will get
    there (:func:`tstd.audit_ops.kept_tables`): when one lands between two
    pages it keeps its place, so the next page neither repeats it nor
    skips it (review round 1).
    """
    return "audit.db" if source == KEPT_SOURCE else source


def _after(source: str, kind: str, key: Key | None) -> tuple[str, list[Any]] | None:
    """The clause for rows past ``key`` in (time, file, kind, id) order, newest first."""
    if key is None:
        return None
    source = _order_name(source)
    ts, k_source, k_kind, rowid = key
    if (source, kind) < (k_source, k_kind):
        return "t.ts <= ?", [ts]
    if (source, kind) > (k_source, k_kind):
        return "t.ts < ?", [ts]
    return "(t.ts < ? OR (t.ts = ? AND t.rowid < ?))", [ts, ts, rowid]


def _shown(value: Any, limit: int | None) -> DetailValue:
    """A stored value as the view shows it: scrubbed text, or a finite number."""
    if value is None or isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("a number that is not finite")
        return value
    if not isinstance(value, str):
        # A BLOB: never written by TST Desk.
        raise ValueError(f"a value of the wrong kind ({type(value).__name__})")
    text = redact_secrets(value)
    if limit is not None and len(text) > limit:
        return f"{text[:limit]}… ({len(text) - limit} more characters)"
    return text


def _row(spec: _Kind, source: str, raw: tuple[Any, ...], limit: int | None) -> AuditRow:
    """One fetched row as an AuditRow. ValueError for a value no reader can use."""
    rowid, ts, session_id = raw[0], raw[1], raw[2]
    shared = dict(zip(_SHARED, raw[3 : 3 + len(_SHARED)], strict=True))
    detail_raw = dict(zip(spec.detail, raw[3 + len(_SHARED) :], strict=True))
    if not isinstance(rowid, int) or isinstance(ts, bool) or not isinstance(ts, int | float):
        raise ValueError(f"a {spec.table} row has no usable id or time")
    if not 0 <= float(ts) <= LAST_TS:
        raise ValueError(f"{spec.table} row {rowid} has a time that is not a time")
    if not isinstance(session_id, str):
        raise ValueError(f"{spec.table} row {rowid} has no usable session")
    fields: dict[str, DetailValue] = {}
    for name, value in shared.items():
        shown = _shown(value, limit)
        # A label or a tool stored as a number in a file someone edited reads as text.
        fields[name] = str(shown) if shown is not None and name != "decision_class" else shown
    detail = {k: _shown(v, limit) for k, v in detail_raw.items()}
    return AuditRow.model_validate(
        {
            # A kept file's name is whatever someone gave it: scrubbed too.
            "source": redact_secrets(source),
            "kind": spec.kind,
            "id": rowid,
            "ts": float(ts),
            "session_id": _shown(session_id, limit),
            **fields,
            "summary": _shown(spec.summary({**shared, **detail_raw}), limit),
            "detail": detail,
        }
    )


def _checked_tables(conn: sqlite3.Connection, source: str, specs: list[_Kind]) -> set[str]:
    """The tables this read touches that the file has, each checked before any filter runs.

    The kept writes are tables this process made from its own ops: not checked.
    """
    wanted = [t for spec in specs for t in (spec.table, *spec.joined)]
    if source == KEPT_SOURCE:
        return set(DATA_COLUMNS) & set(wanted)
    tables = present_tables(conn, dict.fromkeys(wanted))
    for spec in specs:
        if spec.table in tables:
            check_values(conn, spec.table, spec.fields.values())
    for joined, texts in _JOINED.items():
        if joined in tables:
            check_values(conn, joined, texts)
    return tables


def _read_source(
    conn: sqlite3.Connection,
    source: str,
    filters: AuditFilters,
    key: Key | None,
    limit: int | None,
    text_limit: int | None,
) -> list[AuditRow]:
    """One file's matching rows, newest first, at most ``limit`` of each kind."""
    specs = [_KINDS[kind] for kind in filters.kinds or AUDIT_KINDS]
    tables = _checked_tables(conn, source, specs)
    out: list[AuditRow] = []
    for spec in specs:
        if spec.table not in tables:
            continue  # a kept file older than the table: checked in _checked_tables
        found = _where(spec, filters, tables)
        if found is None:
            continue
        clauses, params = found
        after = _after(source, spec.kind, key)
        if after is not None:
            clauses.append(after[0])
            params.extend(after[1])
        shared = ", ".join(_field_sql(spec, name, tables) for name in _SHARED)
        detail = "".join(f", t.{col}" for col in spec.detail)
        sql = (
            f"SELECT t.rowid, t.ts, t.session_id, {shared}{detail} FROM {spec.table} AS t"
            + (f" WHERE {' AND '.join(clauses)}" if clauses else "")
            + " ORDER BY t.ts DESC, t.rowid DESC"
            + (" LIMIT ?" if limit is not None else "")
        )
        if limit is not None:
            params.append(limit)
        out.extend(_row(spec, source, raw, text_limit) for raw in conn.execute(sql, params))
    return out


def _key(row: AuditRow) -> Key:
    return row.ts, _order_name(row.source), row.kind, row.id


def _collect(
    store: GuardedStore | None,
    folder: Path | None,
    filters: AuditFilters,
    key: Key | None,
    limit: int | None,
    text_limit: int | None,
) -> tuple[list[AuditRow], list[str]]:
    """Matching rows from every file, newest first, and the files read."""
    failures: list[Failure] = []
    rows: list[AuditRow] = []
    names: list[str] = []
    with sources(store, folder, failures, every_table=True) as found:
        for name, conn in found:
            try:
                rows.extend(_read_source(conn, name, filters, key, limit, text_limit))
            except sqlite3.Error as exc:
                failures.append((name, said(exc)))
                continue
            except (TypeError, ValueError, OverflowError) as exc:
                failures.append((name, f"a value of the wrong kind: {said(exc)}"))
                continue
            names.append(name)
    if failures:
        raise AuditUnreadable(failures)
    rows.sort(key=_key, reverse=True)
    return rows, names


@dataclass(frozen=True)
class Page:
    """One page of rows, the cursor for the next (None at the end), and the files read."""

    rows: list[AuditRow]
    next_cursor: str | None
    sources: list[str]


def read_page(
    store: GuardedStore | None,
    filters: AuditFilters,
    cursor: str | None = None,
    page_size: int = 100,
    folder: Path | None = None,
) -> Page:
    """The page after ``cursor`` (the first when None). Raises :class:`AuditUnreadable`.

    ValueError for a cursor this module did not make.
    """
    size = max(1, min(page_size, MAX_PAGE_SIZE))
    key = decode_cursor(cursor) if cursor is not None else None
    # One more than a page from each table of each file says whether more follow.
    rows, names = _collect(store, folder, filters, key, size + 1, VIEW_TEXT_LIMIT)
    page = rows[:size]
    more = len(rows) > size
    return Page(page, encode_cursor(_key(page[-1])) if more and page else None, names)


@dataclass(frozen=True)
class Found:
    """Every matching row, and the files they were read from."""

    rows: list[AuditRow]
    sources: list[str]


def read_found(
    store: GuardedStore | None, filters: AuditFilters, folder: Path | None = None
) -> Found:
    """Every matching row, newest first, its text whole (the export), and the files read."""
    rows, names = _collect(store, folder, filters, None, None, None)
    return Found(rows, names)


def read_all(
    store: GuardedStore | None, filters: AuditFilters, folder: Path | None = None
) -> list[AuditRow]:
    """Every matching row, newest first, its text whole. Raises as read_page does."""
    return read_found(store, filters, folder).rows
