"""Chained inserts into one audit table (TD-5420); see :mod:`tstd.audit_chain`."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .audit_hash import SCHEMA_CHANGED, row_hash, sign
from .audit_key import IntegrityKey
from .audit_schema import CHAIN_COLUMNS, Shape
from .audit_structure import StructureMismatch, readback_problem

if TYPE_CHECKING:
    from .audit_chain import Chain


@dataclass(frozen=True)
class Committed:
    """One row a :class:`ChainTx` inserted: its table, rowid and every value stored.

    ``row`` holds the data columns and the chain columns as written. Handed to
    the audit forward (TD-5422) only once the transaction has committed.
    """

    table: str
    rowid: int
    row: Mapping[str, Any]


def _undo_probe(conn: sqlite3.Connection) -> None:
    conn.execute("ROLLBACK TO chain_probe")
    conn.execute("RELEASE chain_probe")


class ChainTx:
    """Inserts inside one :meth:`Chain.transaction`."""

    def __init__(self, chain: Chain, key: IntegrityKey | None) -> None:
        self._chain = chain
        self._key = key
        #: The rows inserted so far, in order: forwarded after the commit (TD-5422).
        self.committed: list[Committed] = []

    def insert(self, table: str, values: Mapping[str, Any]) -> int:
        """Insert one row, chained; returns its rowid.

        The row is first inserted inside a savepoint, so its rowid is known
        (``cursor.lastrowid``, which no column can shadow). When the table's
        columns are as expected, it is read back, so the values hashed are
        exactly what SQLite stores (column affinity: ``1000`` in a REAL
        column comes back ``1000.0``, ``True`` as ``1``, a column default
        filled in); the savepoint is rolled back and the stored values are
        inserted at that rowid with their chain columns, then read back by
        rowid: a row not stored, or stored otherwise, raises
        :class:`StructureMismatch`. When they are not, see
        :meth:`_insert_unexpected`.
        """
        conn = self._chain.conn
        shape = self._chain.shape(table)
        cols = self._chain.data_columns(table)
        names = list(values) if shape.ok else [n for n in values if n in shape.insertable]
        conn.execute("SAVEPOINT chain_probe")
        try:
            cur = conn.execute(
                f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                tuple(values[n] for n in names),
            )
            rowid = int(cur.lastrowid or 0)
            stored = None
            if shape.ok:
                if cur.rowcount != 1:  # dropped by a trigger or an ON CONFLICT IGNORE
                    raise StructureMismatch(f"a row written to {table} was not stored")
                stored = conn.execute(
                    f"SELECT {', '.join(cols)} FROM {table} WHERE rowid = ?", (rowid,)
                ).fetchone()
        except BaseException:
            # A write error such as SQLITE_FULL can roll the whole transaction
            # back, savepoint and all: that error is the one raised, not
            # "no such savepoint" from undoing the probe (review round 8).
            with contextlib.suppress(sqlite3.Error):
                _undo_probe(conn)
            raise
        _undo_probe(conn)
        if stored is None:
            if shape.ok:
                raise StructureMismatch(f"a row written to {table} was not stored")
            return self._insert_unexpected(table, {n: values[n] for n in names}, rowid, shape)
        data = dict(zip(cols, stored, strict=True))
        prev = self._chain.head(table)
        row = {
            **data,
            **dict(zip(CHAIN_COLUMNS, self._chain_values(prev, rowid, data), strict=True)),
        }
        conn.execute(
            f"INSERT INTO {table} (rowid, {', '.join(row)}) VALUES (?{', ?' * len(row)})",
            (rowid, *row.values()),
        )
        # Read back: anything that is not exactly what was hashed is a
        # structure TST Desk did not make (review round 3).
        problem = readback_problem(conn, table, rowid, row)
        if problem is not None:
            raise StructureMismatch(problem)
        self.committed.append(Committed(table, rowid, row))
        return rowid

    def _chain_values(
        self, prev: str, rowid: int, data: Mapping[str, Any]
    ) -> tuple[str, str, str | None, str | None]:
        digest = row_hash(prev, rowid, data)
        key = self._key
        return prev, digest, sign(key, digest) if key else None, key.key_id if key else None

    def _insert_unexpected(self, table: str, data: dict[str, Any], rowid: int, shape: Shape) -> int:
        """Record a row in a table whose columns were changed; never trusted, never refused.

        Only the expected columns that still take an insert are written,
        without naming the rowid (a column may shadow it). The row links to
        the fixed ``schema-changed`` marker and is hashed over the values
        given and the rowid the probe was given.
        """
        chain = dict(
            zip(CHAIN_COLUMNS, self._chain_values(SCHEMA_CHANGED, rowid, data), strict=True)
        )
        row = {**data, **{c: v for c, v in chain.items() if c in shape.insertable}}
        cur = self._chain.conn.execute(
            f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
            tuple(row.values()),
        )
        stored = int(cur.lastrowid or rowid)
        self.committed.append(Committed(table, stored, row))
        return stored
