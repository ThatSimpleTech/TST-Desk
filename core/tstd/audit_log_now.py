"""Where each audit table's chain stands now (TD-5420, rule C).

Outage windows (:mod:`tstd.audit_key_store`) are bound to row positions in
one audit.db: :class:`LogNow` is what they record and compare.

Review round 5, defect 2: a table's mark is taken from its genesis row
(table, through rowid, digest, time made), not its first chained row. A
genesis is written once and never rewritten, so the mark is known as soon
as the chain begins, stays the same for the file's life, and changes when
that genesis is edited (a window then no longer covers that table).
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from .audit_hash import HEX64


@dataclass(frozen=True)
class LogNow:
    """Where each table's chain stands now, for outage windows (:mod:`tstd.audit_key_store`).

    ``newest``: every table's newest rowid (0 when empty). ``tops``: the same
    for the tables with a genesis. ``marks``: 16 hex naming each table's
    genesis row, which tells this audit.db from another (a new one started
    after a set-aside numbers its rows from 1 again).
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


def _mark(table: str, through: int, digest: object, created: object) -> str | None:
    """16 hex naming one genesis row; None when its digest or time is not one TST Desk writes."""
    if not isinstance(digest, str) or not HEX64.fullmatch(digest):
        return None
    if not isinstance(created, int | float) or isinstance(created, bool):
        return None
    text = f"{table} {through} {digest} {float(created)!r}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def log_now(conn: sqlite3.Connection, tables: Iterable[str]) -> LogNow:
    """Read :class:`LogNow`; a table that cannot be read is left out. Never raises."""
    try:
        rows = conn.execute(
            "SELECT table_name, through_rowid, digest, created FROM chain_genesis"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    through: dict[str, int] = {}
    marks: dict[str, str] = {}
    for name, top, digest, created in rows:
        if isinstance(name, str) and type(top) is int:
            through[name] = top
            mark = _mark(name, top, digest, created)
            if mark is not None:
                marks[name] = mark
    newest: dict[str, int] = {}
    for table in tables:
        top = _newest(conn, table)
        if top is not None:
            newest[table] = top
    tops = {t: n for t, n in newest.items() if t in through}
    return LogNow(newest, tops, {t: m for t, m in marks.items() if t in newest})
