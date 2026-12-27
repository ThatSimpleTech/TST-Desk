"""The columns every audit table must have, and a check of the real ones (TD-5420).

The chain hashes a row's rowid and its data columns, so the schema itself
is part of what it vouches for. It is never read from the file to decide
what to hash: a column named ``rowid`` (or ``_rowid_``, ``oid``) shadows
the real rowid in every query, and a generated column shows a value no
insert wrote, while ``PRAGMA table_info`` does not even list generated
columns. So the expected columns are listed here, and
``PRAGMA table_xinfo`` (which lists hidden and generated columns too) is
compared with them. A table that differs in any way is reported as
changed and its rows are not trusted.

``tests/test_audit_chain_schema.py`` checks this list against the
migrations: a migration that adds a column must add it here. A column a
migration adds to a table that already has the chain columns lands after
them (``ALTER TABLE ... ADD COLUMN``): it is listed in
:data:`LATE_COLUMNS` too, so the expected order is the real one.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

CHAIN_COLUMNS = ("prev_hash", "row_hash", "mac", "key_id")

#: Schema v11 (TD-5423): which delegate, workflow task or checker child's run
#: wrote a row, and the ``delegate`` or ``workflow`` call that started it.
#: NULL for the session's own rows, so rows from before v11 hash as they did.
WORKER_COLUMNS = ("worker_id", "parent_call_id")
#: The tables a child's run writes rows of its own to: its tool calls, its
#: ledger decisions and its model calls. Its approvals name its tool call
#: row (``approvals.tool_call``), so they carry no copy of the two ids.
WORKER_TABLES = ("tool_calls", "decisions", "model_calls")
#: Also v11, on a ``delegate`` or ``workflow`` call's own ``tool_calls`` row:
#: the runs it started, their ``worker_id`` values separated by spaces, as
#: the daemon said at spawn (``worker_run_started``). Call ids repeat across
#: replies, so this, not ``parent_call_id``, is what joins a run to its call.
SPAWNED_RUNS = "spawned_runs"
#: Schema v12 (TD-5525): which turn a model call was made for. A call is written
#: as soon as it finishes, before its turn has a row (and so an id) to name, so
#: both carry this key instead: a random one per turn. NULL for a call no turn
#: made, a turn without calls, and rows from before v12, whose calls hold the
#: turn's row number in ``turn_id``.
TURN_KEY = "turn_key"
#: Data columns added after the chain columns, by the schema step that added them.
LATE_STEPS: dict[int, dict[str, tuple[str, ...]]] = {
    11: {
        **{t: WORKER_COLUMNS for t in WORKER_TABLES},
        "tool_calls": (*WORKER_COLUMNS, SPAWNED_RUNS),
    },
    12: {"turns": (TURN_KEY,), "model_calls": (TURN_KEY,)},
}
#: The same columns by table, in the order they were added.
LATE_COLUMNS: dict[str, tuple[str, ...]] = {
    table: tuple(c for step in LATE_STEPS.values() for c in step.get(table, ()))
    for table in dict.fromkeys(t for step in LATE_STEPS.values() for t in step)
}


def _adds(step: int) -> str:
    """The SQL of the schema step that adds its late columns."""
    return "\n".join(
        f"ALTER TABLE {table} ADD COLUMN {column} TEXT;"
        for table, columns in LATE_STEPS[step].items()
        for column in columns
    )


SCHEMA_V11 = _adds(11)
SCHEMA_V12 = _adds(12)

#: Each chained table's data columns, in schema order; every one also has
#: :data:`CHAIN_COLUMNS`.
DATA_COLUMNS: dict[str, tuple[str, ...]] = {
    "sessions": ("session_id", "workspace_path", "started_at"),
    "turns": ("session_id", "turn_index", "tier", "tokens", "cost", "duration", "ts", TURN_KEY),
    "tool_calls": (
        "session_id",
        "tool_call_id",
        "name",
        "arguments",
        "decision_class",
        "status",
        "result_hash",
        "ts",
        *WORKER_COLUMNS,
        SPAWNED_RUNS,
    ),
    "decisions": (
        "session_id",
        "decision_class",
        "what",
        "why",
        "commit_sha",
        "ts",
        *WORKER_COLUMNS,
    ),
    "model_calls": (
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
        *WORKER_COLUMNS,
        TURN_KEY,
    ),
    "judgments": (
        "session_id",
        "connector",
        "payload_digest",
        "label",
        "confidence",
        "latency_ms",
        "cost",
        "cache_hit",
        "decision_class",
        "ts",
    ),
    "allowed_calls": ("tool_call", "allowed_by"),
    "steers": (
        "session_id",
        "message_id",
        "into_turn_id",
        "turn_index",
        "step",
        "after_tool_calls",
        "ts",
    ),
    "questions": ("session_id", "tool_call_id", "questions", "outcome", "answers", "ts"),
    "hook_runs": (
        "session_id",
        "hook_id",
        "source",
        "event",
        "command",
        "tool_call_id",
        "result",
        "exit_code",
        "reason",
        "context",
        "duration_ms",
        "ts",
    ),
    "network_egress": (
        "session_id",
        "tool_call_id",
        "host",
        "port",
        "address",
        "verdict",
        "reason",
        "ts",
    ),
    # Schema v10 (TD-5421): who decided each pending approval, and how.
    "approvals": (
        "session_id",
        "tool_call_id",
        "tool_call",
        "outcome",
        "approver_kind",
        "approver",
        "reason",
        "ts",
    ),
}

#: The ``INTEGER PRIMARY KEY`` column that is the table's rowid. It is not
#: hashed as a column (the rowid is), except ``allowed_calls.tool_call``,
#: which is data too. ``sessions`` has a plain rowid.
ROWID_ALIAS: dict[str, str] = {
    **{t: "id" for t in DATA_COLUMNS if t not in ("sessions", "allowed_calls")},
    "allowed_calls": "tool_call",
}

GENESIS_COLUMNS = ("table_name", "through_rowid", "digest", "mac", "key_id", "created")

_ROWID_NAMES = {"rowid", "_rowid_", "oid"}


def expected_columns(table: str) -> tuple[str, ...]:
    """Every column ``table`` must have, in schema order."""
    if table == "chain_genesis":
        return GENESIS_COLUMNS
    alias = ROWID_ALIAS.get(table)
    head = (alias,) if alias is not None and alias not in DATA_COLUMNS[table] else ()
    late = LATE_COLUMNS.get(table, ())
    data = tuple(c for c in DATA_COLUMNS[table] if c not in late)
    return head + data + CHAIN_COLUMNS + late


@dataclass(frozen=True)
class Shape:
    """What the file's schema for one table is, compared with the expected one."""

    #: Why the table cannot be trusted, or None when it is exactly as expected.
    changed: str | None
    #: Expected columns that exist and accept an insert (not generated).
    insertable: frozenset[str]

    @property
    def ok(self) -> bool:
        return self.changed is None


def read_shape(conn: sqlite3.Connection, table: str) -> Shape:
    """Compare ``table``'s real columns with the expected ones. Never raises on content."""
    kind = conn.execute("SELECT type FROM sqlite_master WHERE name = ?", (table,)).fetchone()
    if kind is None or kind[0] != "table":
        return Shape("the table is gone or is no longer a table", frozenset())
    info = conn.execute(f"PRAGMA table_xinfo({table})").fetchall()
    # cid, name, type, notnull, default, pk, hidden
    names = [str(r[1]) for r in info]
    expected = expected_columns(table)
    insertable = frozenset(str(r[1]) for r in info if r[6] == 0 and str(r[1]) in expected)
    return Shape(_why_changed(conn, table, info, names, expected), insertable)


def _why_changed(
    conn: sqlite3.Connection,
    table: str,
    info: list[tuple[object, ...]],
    names: list[str],
    expected: tuple[str, ...],
) -> str | None:
    shadow = sorted(n for n in names if n.lower() in _ROWID_NAMES)
    if shadow:
        return f"a column named {shadow[0]} was added, which hides the real row numbers"
    generated = sorted(str(r[1]) for r in info if r[6] != 0)
    if generated:
        return f"column {generated[0]} was made a generated column"
    lowered = {e.lower() for e in expected}
    extra = sorted(n for n in names if n.lower() not in lowered)
    if extra:
        return f"a column {extra[0]} that TST Desk never made was added"
    missing = sorted(set(expected) - set(names))
    if missing:
        return f"column {missing[0]} was removed"
    alias = ROWID_ALIAS.get(table)
    if alias is not None:
        keys = [r for r in info if isinstance(r[5], int) and r[5] > 0]
        if len(keys) != 1 or keys[0][1] != alias or str(keys[0][2]).upper() != "INTEGER":
            return f"column {alias} is no longer the row number"
    try:
        conn.execute(f"SELECT rowid FROM {table} LIMIT 0")
    except sqlite3.OperationalError:
        return "the table no longer has row numbers"
    return None
