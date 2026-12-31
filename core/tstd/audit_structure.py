"""The audit database's structure is what this build's migrations make (TD-5420, round 3).

The file's structure is not trusted any more than its rows. A trigger can
rewrite a row as it is inserted (so TST Desk hashes and signs forged
values), drop it silently (``RAISE(IGNORE)``, a table rebuilt with
``ON CONFLICT IGNORE``), or delete it after; a renamed or dropped table or
column, an added unique index, or a ``sqlite_sequence`` at its ceiling
makes every insert fail. None of that changes a row the chain covers.

So the expected structure is built once per process: :data:`MIGRATIONS`
applied to a fresh in-memory database, and its ``sqlite_master`` read
(type, name, table, SQL). The real ``sqlite_master`` must equal it exactly,
and every ``sqlite_sequence`` value must be at least its table's newest
rowid and far below the 64-bit ceiling. A database migrated from any older
version compares equal: the same steps make the same SQL.
"""

from __future__ import annotations

import functools
import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from .clip_text import keep_start

Entry = tuple[str, str, str, str | None]

#: A ``sqlite_sequence`` value above this is not one TST Desk reached: at
#: 2**63 - 1 every AUTOINCREMENT insert fails.
SEQ_CEILING = 2**62


class StructureMismatch(Exception):
    """The database is not the one TST Desk made; ``why`` says what differed.

    ``kind`` is how it is set aside: ``newer`` for a log a newer TST Desk
    migrated, which this build cannot check (TD-5421), else ``tampered``.
    """

    def __init__(self, why: str, kind: Literal["tampered", "newer"] = "tampered") -> None:
        super().__init__(why)
        self.why = why
        self.kind: Literal["tampered", "newer"] = kind


def _text(value: object) -> str:
    """Stored text read as bytes, so a name that is not UTF-8 differs instead of raising."""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def read_master(conn: sqlite3.Connection) -> frozenset[Entry]:
    # Read as BLOBs: a trigger named with bytes that are not UTF-8 made every
    # read of sqlite_master raise, so every write failed (review round 4).
    rows = conn.execute(
        "SELECT CAST(type AS BLOB), CAST(name AS BLOB), CAST(tbl_name AS BLOB),"
        " CAST(sql AS BLOB) FROM sqlite_master"
    ).fetchall()
    return frozenset(
        (_text(t), _text(n), _text(tbl), None if s is None else _text(s)) for t, n, tbl, s in rows
    )


@functools.cache
def expected_master() -> frozenset[Entry]:
    """``sqlite_master`` of a database this build creates and migrates."""
    from .audit import MIGRATIONS, AuditStore

    conn = sqlite3.connect(":memory:")
    try:
        AuditStore._migrate(conn, MIGRATIONS)
        return read_master(conn)
    finally:
        conn.close()


def newer_schema(conn: sqlite3.Connection) -> int | None:
    """The schema version the file claims, when it is one this build does not know.

    A newer TST Desk migrated it past this build's last step, or someone
    wrote the row: either way this build cannot check it (TD-5421). Never
    raises: a file whose version cannot be read claims nothing.
    """
    from .audit import MIGRATIONS

    try:
        row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
    except sqlite3.Error:
        return None
    claimed = row[0] if row else None
    if isinstance(claimed, int) and not isinstance(claimed, bool) and claimed > len(MIGRATIONS):
        return claimed
    return None


def schema_cookie(conn: sqlite3.Connection) -> int:
    """SQLite's schema version: it changes whenever any connection changes the structure."""
    return int(conn.execute("PRAGMA schema_version").fetchone()[0])


def _short(value: object) -> str:
    # Names and values here come from the file: shown, but never at length.
    text = repr(value) if not isinstance(value, str) else value
    return keep_start(text, 60, "...")


def _describe(real: frozenset[Entry], expected: frozenset[Entry]) -> str | None:
    by_name = {(e[0], e[1]): e for e in expected}
    found = {(e[0], e[1]): e for e in real}
    changes: list[str] = []
    for key in sorted(set(by_name) | set(found)):
        kind, name = _short(key[0]), _short(key[1])
        if key not in found:
            changes.append(f"the {kind} {name} is gone")
        elif key not in by_name:
            article = "an" if kind[:1] in "aeiou" else "a"
            changes.append(f"{article} {kind} {name} that TST Desk never made was added")
        elif found[key] != by_name[key]:
            changes.append(f"the {kind} {name} was changed")
    if not changes:
        return None
    more = f" (and {len(changes) - 3} more)" if len(changes) > 3 else ""
    return "; ".join(changes[:3]) + more


def _sequence_problem(conn: sqlite3.Connection) -> str | None:
    autoincrement = {
        e[1] for e in expected_master() if e[0] == "table" and "AUTOINCREMENT" in (e[3] or "")
    }
    seen: set[str] = set()
    rows = conn.execute("SELECT CAST(name AS BLOB), seq FROM sqlite_sequence").fetchall()
    for raw, seq in rows:
        name = _text(raw)
        if name not in autoincrement:
            return f"sqlite_sequence names {_short(repr(name))}, which has no sequence"
        if name in seen:
            return f"sqlite_sequence holds {name} twice"
        seen.add(name)
        if not isinstance(seq, int) or isinstance(seq, bool) or not 0 <= seq <= SEQ_CEILING:
            return f"sqlite_sequence for {name} was set to {_short(repr(seq))}"
        newest = conn.execute(f"SELECT MAX(rowid) FROM {name}").fetchone()[0]
        if newest is not None and seq < newest:
            return f"sqlite_sequence for {name} is below its newest row"
    return None


def structure_problem(conn: sqlite3.Connection) -> str | None:
    """What makes this database's structure differ from the expected one, or None."""
    why = _describe(read_master(conn), expected_master())
    if why is not None:
        return why
    return _sequence_problem(conn)


def _same(a: Any, b: Any) -> bool:
    return type(a) is type(b) and a == b


def readback_problem(
    conn: sqlite3.Connection, table: str, rowid: int, values: Mapping[str, Any]
) -> str | None:
    """Whether the row at ``rowid`` holds exactly ``values``; what differs if not."""
    cols: Sequence[str] = list(values)
    row = conn.execute(
        f"SELECT {', '.join(cols)} FROM {table} WHERE rowid = ?", (rowid,)
    ).fetchone()
    if row is None:
        return f"a row written to {table} was not stored"
    for col, got in zip(cols, row, strict=True):
        if not _same(got, values[col]):
            return f"a row written to {table} was stored with a different {col}"
    return None
