"""Where each audit table's chain stands now (TD-5420, rule C).

Outage windows (:mod:`tstd.audit_key_store`) are bound to row positions in
one audit.db: :class:`LogNow` is what they record and compare.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from .audit_hash import HEX64


@dataclass(frozen=True)
class LogNow:
    """Where each table's chain stands now, for outage windows (:mod:`tstd.audit_key_store`).

    ``newest``: every table's newest rowid (0 when empty). ``tops``: the same
    for the tables with a genesis. ``marks``: the first 16 hex of each
    table's first chained row hash, which tells this audit.db from another
    (a new one started after a set-aside numbers its rows from 1 again).
    """

    newest: dict[str, int]
    tops: dict[str, int]
    marks: dict[str, str]


def _newest(conn: sqlite3.Connection, table: str) -> int | None:
    try:
        top = conn.execute(f"SELECT max(rowid) FROM {table}").fetchone()[0]
    except sqlite3.Error:
        return None
    return top if isinstance(top, int) else 0


def _mark(conn: sqlite3.Connection, table: str, through: int) -> str | None:
    """The first chained row's hash prefix: the first row after the genesis's ``through``."""
    try:
        first = conn.execute(
            f"SELECT row_hash FROM {table} WHERE rowid > ? ORDER BY rowid LIMIT 1", (through,)
        ).fetchone()
    except sqlite3.Error:
        return None
    value = first[0] if first is not None else None
    return value[:16] if isinstance(value, str) and HEX64.fullmatch(value) else None


def log_now(conn: sqlite3.Connection, tables: Iterable[str]) -> LogNow:
    """Read :class:`LogNow`; a table that cannot be read is left out. Never raises."""
    try:
        rows = conn.execute("SELECT table_name, through_rowid FROM chain_genesis").fetchall()
    except sqlite3.Error:
        rows = []
    through = {t: n for t, n in rows if isinstance(t, str) and type(n) is int}
    newest: dict[str, int] = {}
    marks: dict[str, str] = {}
    for table in tables:
        top = _newest(conn, table)
        if top is not None:
            newest[table] = top
        mark = _mark(conn, table, through[table]) if table in through else None
        if mark is not None:
            marks[table] = mark
    tops = {t: n for t, n in newest.items() if t in through}
    return LogNow(newest, tops, marks)
