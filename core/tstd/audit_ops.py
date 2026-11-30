"""Audit write ops as data, so a kept op can be replayed and journaled (TD-5420, round 7).

Every write the audit store makes is one op: a session attach or create
(:class:`SessionOp`), or the rows of one fact (:class:`RowsOp`: a turn and
its model calls, a tool call and its ``allowed_calls`` row). An op is plain
data: values are JSON scalars, and a row that refers to an earlier row of
the same op names it by position (:attr:`Insert.refs`), so when the op is
run again in another file every id it hands out is that file's. That is
what lets an op a lock stopped be kept in order, written later, and, at
close, kept in ``audit.pending.jsonl`` across a restart.
"""

from __future__ import annotations

import json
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


def to_json(op: WriteOp) -> str:
    if isinstance(op, SessionOp):
        return json.dumps(
            {
                "op": "session",
                "session_id": op.session_id,
                "workspace": op.workspace,
                "started_at": op.started_at,
                "attach": op.attach,
            },
            ensure_ascii=False,
        )
    return json.dumps(
        {
            "op": "rows",
            "session_id": op.session_id,
            "session": list(op.session) if op.session is not None else None,
            "inserts": [
                {"table": i.table, "values": dict(i.values), "refs": dict(i.refs)}
                for i in op.inserts
            ],
        },
        ensure_ascii=False,
    )


def from_json(line: str) -> WriteOp:
    """One op from its journal line; raises ValueError, KeyError or TypeError if it is not one."""
    data = json.loads(line)
    if data["op"] == "session":
        return SessionOp(
            str(data["session_id"]),
            str(data["workspace"]),
            float(data["started_at"]),
            bool(data["attach"]),
        )
    if data["op"] != "rows":
        raise ValueError(f"unknown audit op {data['op']!r}")
    session = data["session"]
    return RowsOp(
        session_id=None if data["session_id"] is None else str(data["session_id"]),
        inserts=tuple(
            Insert(
                str(i["table"]), dict(i["values"]), {str(k): int(v) for k, v in i["refs"].items()}
            )
            for i in data["inserts"]
        ),
        session=(str(session[0]), float(session[1])) if session is not None else None,
    )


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
