"""Audit write ops as data, so a kept op can be written later (TD-5420, rounds 7 and 8).

Every write the audit store makes is one op: a session attach or create
(:class:`SessionOp`), or the rows of one fact (:class:`RowsOp`: a turn and
its model calls, a tool call and its ``allowed_calls`` row). An op is plain
data: values are JSON scalars, and a row that refers to an earlier row of
the same op names it by position (:attr:`Insert.refs`), so when the op is
run again in another file every id it hands out is that file's. That is
what lets an op a lock stopped be kept in order, in memory, and written
later while TST Desk runs.

Text that is not valid UTF-8 (a lone surrogate, which a str can hold) is
replaced with U+FFFD before an op is built (:func:`valid_text`): SQLite
and the row hash cannot encode it, and it made a write and close() raise
(review round 8).
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

#: The columns of a ``model_calls`` row, read back for a spend read of kept ops.
MODEL_CALL_COLUMNS = (
    "session_id",
    "turn_id",
    "tier",
    "model",
    "prompt_tokens",
    "cached_prompt_tokens",
    "completion_tokens",
    "cost",
    "is_classifier",
    "ts",
    # TD-5423: the usage export names a child's run and its parent call.
    "worker_id",
    "parent_call_id",
)
#: A session's start row: its workspace and when it started.
SessionDetails = tuple[str, float]


@dataclass(frozen=True)
class Insert:
    """One row; ``refs`` maps a column to the earlier insert of the op whose rowid it takes."""

    table: str
    values: Mapping[str, Any]
    refs: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class SessionOp:
    """A session's start row, written once.

    ``attach``: an existing row for the same workspace stands (a revive). Not
    ``attach``: only an identical row does. Otherwise the insert conflicts.
    """

    session_id: str
    workspace: str
    started_at: float
    attach: bool


@dataclass(frozen=True)
class RowsOp:
    """The rows of one fact, in one transaction.

    ``session`` is the session's start row as known when the op was made or
    kept: written first when the file has none (a new file after a
    set-aside), so a kept op never fails for its missing parent.
    """

    session_id: str | None
    inserts: tuple[Insert, ...]
    session: SessionDetails | None = None


WriteOp = SessionOp | RowsOp


_SURROGATE = re.compile("[\ud800-\udfff]")


def valid_text(value: str) -> str:
    """``value`` with every lone surrogate replaced by U+FFFD, so it encodes as UTF-8."""
    return _SURROGATE.sub("\ufffd", value)


def valid_values(values: Mapping[str, Any]) -> dict[str, Any]:
    """``values`` with each text value made :func:`valid_text`."""
    return {k: valid_text(v) if isinstance(v, str) else v for k, v in values.items()}


def kept_spend(ops: Iterable[WriteOp]) -> sqlite3.Connection | None:
    """The ``model_calls`` rows of kept, unwritten ops, as an in-memory table; None if none.

    A spend read sums them with the files on disk, so spend a lock kept from
    landing is never read as $0 (review round 7). A row's ``turn_id`` is its
    turn's, still unwritten, so it is NULL here.
    """
    rows = [
        tuple(None if c in i.refs else i.values.get(c) for c in MODEL_CALL_COLUMNS)
        for op in ops
        if isinstance(op, RowsOp)
        for i in op.inserts
        if i.table == "model_calls"
    ]
    if not rows:
        return None
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.execute(f"CREATE TABLE model_calls ({', '.join(MODEL_CALL_COLUMNS)})")
    conn.executemany(
        f"INSERT INTO model_calls VALUES ({', '.join('?' * len(MODEL_CALL_COLUMNS))})", rows
    )
    return conn


def kept_tables(
    ops: Iterable[WriteOp], start: Mapping[str, int] | None = None
) -> sqlite3.Connection | None:
    """Every row of kept, unwritten ops, as in-memory tables; None if none (TD-5421).

    For the Audit view, which shows every kind of row: a write a lock kept
    from landing is still on record. Each table has the columns TST Desk
    makes, its row number as ``rowid``, and a row that refers to an earlier
    row of its op (an ``allowed_calls`` row's tool call) takes that row's
    number here, as it would in the file.

    ``start`` is the row number each table's next row gets in the file the
    ops will land in. Numbered from there, oldest op first as they land, a
    kept row has here the number it will have there, so a page cursor past
    it still holds once it lands (review round 1).
    """
    from .audit_schema import DATA_COLUMNS, ROWID_ALIAS

    rows = [op for op in ops if isinstance(op, RowsOp) and op.inserts]
    if not rows:
        return None
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    for table, cols in DATA_COLUMNS.items():
        alias = ROWID_ALIAS.get(table)
        head = [f"{alias} INTEGER PRIMARY KEY"] if alias and alias not in cols else []
        body = [f"{c} INTEGER PRIMARY KEY" if c == alias else c for c in cols]
        conn.execute(f"CREATE TABLE {table} ({', '.join(head + body)})")
    following = dict(start or {})
    for op in rows:
        made: list[int | None] = []
        for insert in op.inserts:
            values: dict[str, Any] = {c: insert.values.get(c) for c in DATA_COLUMNS[insert.table]}
            for col, earlier in insert.refs.items():
                values[col] = made[earlier] if 0 <= earlier < len(made) else None
            numbered = insert.table in following and ROWID_ALIAS.get(insert.table) not in values
            if numbered:
                values = {"rowid": following[insert.table], **values}
                following[insert.table] += 1
            # Otherwise a NULL row number is given the next one, as in the file.
            cur = conn.execute(
                f"INSERT INTO {insert.table} ({', '.join(values)})"
                f" VALUES ({', '.join('?' * len(values))})",
                list(values.values()),
            )
            made.append(cur.lastrowid)
    return conn
