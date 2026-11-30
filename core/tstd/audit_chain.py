"""A hash chain over every audit table (TD-5420).

Each table is its own chain, in rowid order. A row stores:

- ``prev_hash``: the previous row's ``row_hash``, or the table's genesis digest;
- ``row_hash``: SHA-256 hex of ``prev_hash + "\\n" + canonical JSON`` of the
  row's data columns (every column but ``id``, the rowid, and these four);
- ``mac``: HMAC-SHA256 of ``row_hash`` with the integrity key (``audit_key``);
- ``key_id``: which key, as its first 16 hex of SHA-256.

Rows written before chaining began have all four NULL. They are covered by
``chain_genesis``: one row per table, made for every table at once the first
time the chain is used, holding a digest over those older rows. Nothing here
updates or deletes a row; the genesis is inserted, never rewritten.

What it guarantees: an edit, insertion or deletion of any row before the
newest is detected. Deleting the newest rows, or the whole file, is not;
anyone holding both the database and the key can rewrite history.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .audit_key import IntegrityKey, known_keys, resolve_key

CHAINED_TABLES: tuple[str, ...] = (
    "sessions",
    "turns",
    "tool_calls",
    "decisions",
    "model_calls",
    "judgments",
    "allowed_calls",
    "steers",
    "questions",
    "hook_runs",
    "network_egress",
)
CHAIN_COLUMNS = ("prev_hash", "row_hash", "mac", "key_id")
_NOT_DATA = {"id", *CHAIN_COLUMNS}

# A table a later migration adds must insert its own genesis row in that
# migration: a missing genesis beside others is reported as removed.
SCHEMA_V9 = "\n".join(
    [f"ALTER TABLE {t} ADD COLUMN {c} TEXT;" for t in CHAINED_TABLES for c in CHAIN_COLUMNS]
    + [
        "CREATE TABLE chain_genesis (",
        "    table_name TEXT PRIMARY KEY,",
        "    through_rowid INTEGER NOT NULL,",
        "    digest TEXT NOT NULL,",
        "    mac TEXT,",
        "    key_id TEXT,",
        "    created REAL NOT NULL",
        ");",
    ]
)

KeyState = Literal["keychain", "file", "none"]


def canonical(row: Mapping[str, Any]) -> str:
    """The row's data columns as the one JSON text that is hashed."""
    return json.dumps(
        dict(row),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=lambda v: v.hex() if isinstance(v, bytes) else str(v),
    )


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def row_hash(prev_hash: str, row: Mapping[str, Any]) -> str:
    return _sha(prev_hash + "\n" + canonical(row))


def sign(key: IntegrityKey, message: str) -> str:
    return hmac.new(key.secret, message.encode("utf-8"), hashlib.sha256).hexdigest()


def mac_matches(key: IntegrityKey, message: str, mac: str) -> bool:
    return hmac.compare_digest(sign(key, message), mac)


def genesis_message(table: str, through: int, digest: str) -> str:
    """What a genesis row's MAC covers: moving its bound is detected too."""
    return f"{table}\n{through}\n{digest}"


@dataclass(frozen=True)
class BadRow:
    """The first place the chain does not hold. ``rowid`` None is the genesis."""

    table: str
    rowid: int | None
    why: str

    def describe(self) -> str:
        where = f"row {self.rowid}" if self.rowid is not None else "its rows before the chain"
        return f"{self.table} {where}: {self.why}"


class ChainBroken(Exception):
    """An export was refused because the chain check failed (TD-5420)."""

    def __init__(self, bad: BadRow) -> None:
        super().__init__(f"the audit log was changed at {bad.describe()}")
        self.bad = bad


@dataclass(frozen=True)
class ChainReport:
    """What :meth:`AuditStore.verify_chain` found."""

    rows_checked: int
    first_bad: BadRow | None
    unsigned: int
    unsigned_since: float | None
    unchecked: int
    key_source: KeyState

    @property
    def ok(self) -> bool:
        return self.first_bad is None


class Chain:
    """Chained inserts and verification for one connection. Thread-safe."""

    def __init__(self, conn: sqlite3.Connection, data_dir: Path | None) -> None:
        self._conn = conn
        self._data_dir = data_dir
        self._lock = threading.Lock()
        self._key: IntegrityKey | None = None
        self._key_looked_up = False
        self._columns: dict[str, tuple[str, ...]] = {}
        self._genesis: dict[str, tuple[int, str]] = {}

    # ── Key ────────────────────────────────────────────────────────────

    def _signing_key(self) -> IntegrityKey | None:
        # Looked up on first use, in the caller's (worker) thread.
        if not self._key_looked_up:
            self._key = resolve_key(self._data_dir)
            self._key_looked_up = True
        return self._key

    def key_state(self) -> KeyState:
        key = self._signing_key()
        return key.source if key is not None else "none"

    # ── Writing ────────────────────────────────────────────────────────

    @contextmanager
    def transaction(self) -> Iterator[ChainTx]:
        """One write transaction; every insert inside it is chained."""
        key = self._signing_key()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._ensure_genesis(key)
                yield ChainTx(self, key)
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                # Genesis rows made in this transaction are gone with it.
                self._genesis = {}
                raise

    def data_columns(self, table: str) -> tuple[str, ...]:
        cols = self._columns.get(table)
        if cols is None:
            info = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
            cols = tuple(str(r[1]) for r in info if str(r[1]) not in _NOT_DATA)
            self._columns[table] = cols
        return cols

    def _ensure_genesis(self, key: IntegrityKey | None) -> None:
        """Make every table's genesis, once, if the chain has not begun.

        A chain that has begun and lost a genesis is left as it is for
        verification to report; making a new one would bless the damage.
        """
        if len(self._genesis) == len(CHAINED_TABLES):
            return
        rows = self._conn.execute(
            "SELECT table_name, through_rowid, digest FROM chain_genesis"
        ).fetchall()
        if not rows and not self._any_chained_row():
            now = time.time()
            for table in CHAINED_TABLES:
                through, digest, _ = self.pre_chain_digest(table, None)
                mac = sign(key, genesis_message(table, through, digest)) if key else None
                self._conn.execute(
                    "INSERT INTO chain_genesis (table_name, through_rowid, digest, mac,"
                    " key_id, created) VALUES (?, ?, ?, ?, ?, ?)",
                    (table, through, digest, mac, key.key_id if key else None, now),
                )
                rows.append((table, through, digest))
        self._genesis = {str(t): (int(r), str(d)) for t, r, d in rows}

    def _any_chained_row(self) -> bool:
        return any(
            self._conn.execute(f"SELECT 1 FROM {t} WHERE row_hash IS NOT NULL LIMIT 1").fetchone()
            for t in CHAINED_TABLES
        )

    def pre_chain_digest(self, table: str, through: int | None) -> tuple[int, str, int]:
        """Bound, digest and count of rows up to ``through`` (all when None), a line each."""
        cols = self.data_columns(table)
        where = "" if through is None else f" WHERE rowid <= {int(through)}"
        cur = self._conn.execute(
            f"SELECT rowid, {', '.join(cols)} FROM {table}{where} ORDER BY rowid"
        )
        digest = hashlib.sha256()
        last = count = 0
        for row in cur:
            last = int(row[0])
            count += 1
            line = canonical(dict(zip(cols, row[1:], strict=True))) + "\n"
            digest.update(line.encode("utf-8", "surrogatepass"))
        return (last if through is None else through), digest.hexdigest(), count

    def head(self, table: str) -> str:
        """The hash a new row in ``table`` links to."""
        last = self._conn.execute(
            f"SELECT row_hash FROM {table} ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        if last is not None and last[0] is not None:
            return str(last[0])
        genesis = self._genesis.get(table)
        return genesis[1] if genesis is not None else ""

    # ── Verifying ──────────────────────────────────────────────────────

    def verify(self) -> ChainReport:
        """Check every genesis and every chained row; stop at the first bad one."""
        from .audit_verify import Verifier

        if len(self._genesis) < len(CHAINED_TABLES):
            # Begin the chain if no insert has yet, so a fresh log verifies.
            with self.transaction():
                pass
        keys, keychain_answered = known_keys(self._data_dir, self._signing_key())
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                found = Verifier(self, keys, keychain_answered).run()
            finally:
                self._conn.rollback()
        return ChainReport(*found, key_source=self.key_state())

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn


class ChainTx:
    """Inserts inside one :meth:`Chain.transaction`."""

    def __init__(self, chain: Chain, key: IntegrityKey | None) -> None:
        self._chain = chain
        self._key = key

    def insert(self, table: str, values: Mapping[str, Any]) -> int:
        """Insert one row, chained; returns its rowid.

        The row is first inserted inside a savepoint and read back, so the
        values hashed are exactly what SQLite stores (column affinity:
        ``1000`` in a REAL column comes back ``1000.0``, ``True`` as ``1``,
        a column default filled in). The savepoint is rolled back and the
        stored values are inserted with their chain columns.
        """
        conn = self._chain.conn
        cols = self._chain.data_columns(table)
        names = list(values)
        conn.execute("SAVEPOINT chain_probe")
        try:
            cur = conn.execute(
                f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                tuple(values[n] for n in names),
            )
            stored = conn.execute(
                f"SELECT {', '.join(cols)} FROM {table} WHERE rowid = ?", (cur.lastrowid,)
            ).fetchone()
        finally:
            conn.execute("ROLLBACK TO chain_probe")
            conn.execute("RELEASE chain_probe")
        data = dict(zip(cols, stored, strict=True))
        prev = self._chain.head(table)
        digest = row_hash(prev, data)
        key = self._key
        chain_values = (
            prev,
            digest,
            sign(key, digest) if key else None,
            key.key_id if key else None,
        )
        all_cols = [*cols, *CHAIN_COLUMNS]
        cur = conn.execute(
            f"INSERT INTO {table} ({', '.join(all_cols)})"
            f" VALUES ({', '.join('?' * len(all_cols))})",
            (*data.values(), *chain_values),
        )
        return int(cur.lastrowid or 0)
