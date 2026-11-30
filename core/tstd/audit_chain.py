"""A hash chain over every audit table (TD-5420).

Each table is its own chain, in rowid order. A row stores:

- ``prev_hash``: the previous row's ``row_hash``, or the table's genesis digest;
- ``row_hash``: SHA-256 hex of ``prev_hash + "\\n" + canonical JSON`` of the
  row: its rowid (key ``rowid``) and every data column that is not NULL
  (every column but ``id``, which is the rowid, and these four);
- ``mac``: HMAC-SHA256 of ``row_hash`` with the integrity key (``audit_key``);
- ``key_id``: which key, as its first 16 hex of SHA-256.

Rows written before chaining began have all four NULL. They are covered by
``chain_genesis``: one row per table, made the first time the chain is used,
holding a digest over those older rows. Nothing here updates or deletes a
row; a genesis is inserted, never rewritten, and once a data folder's log
was chained (``audit_marker``) no genesis is made over rows that exist.

What it guarantees: an edit, insertion, deletion or renumbering of any row
before the newest is detected. Deleting the newest rows, or the whole file,
is not; anyone holding both the database and the key can rewrite history.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .audit_hash import (
    HEX64,
    REMOVED,
    canonical,
    genesis_message,
    lenient_text,
    row_hash,
    sign,
)
from .audit_key import IntegrityKey, known_keys, resolve_key
from .audit_marker import chain_was_begun, record_chain_begun
from .logging import get_logger

log = get_logger("tstd.audit_chain")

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
    """An export was refused because Doctor's audit row fails (TD-5420)."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True)
class ChainReport:
    """What :meth:`AuditStore.verify_chain` found."""

    rows_checked: int
    first_bad: BadRow | None
    unsigned: int
    unsigned_since: float | None
    unchecked: int
    key_source: KeyState
    key_file_unreadable: bool = False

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
        self._key_file_unreadable = False
        self._keychain_usable = False
        self._key_looked_up = False
        self._columns: dict[str, tuple[str, ...]] = {}
        # Per table, the digest its first chained row links to. None until read.
        self._genesis: dict[str, str] | None = None

    # ── Key ────────────────────────────────────────────────────────────

    def _signing_key(self) -> IntegrityKey | None:
        # Looked up on first use, in the caller's (worker) thread.
        if not self._key_looked_up:
            found = resolve_key(self._data_dir)
            self._key, self._key_file_unreadable = found.key, found.file_unreadable
            self._keychain_usable = found.keychain_usable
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
            self._begin(key)
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield ChainTx(self, key)
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise

    def data_columns(self, table: str) -> tuple[str, ...]:
        cols = self._columns.get(table)
        if cols is None:
            info = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
            cols = tuple(str(r[1]) for r in info if str(r[1]) not in _NOT_DATA)
            self._columns[table] = cols
        return cols

    def _begin(self, key: IntegrityKey | None) -> None:
        """Read the genesis rows, making them first if the chain has not begun.

        Its own transaction, committed before any chained insert, so a failed
        first insert cannot take the genesis with it. Call with the lock held.
        """
        if self._genesis is not None:
            return
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            genesis = self._read_genesis()
            if genesis is not None and not genesis and not self._any_chained_row():
                genesis = self._make_genesis(key)
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        self._genesis = genesis or {}

    def _read_genesis(self) -> dict[str, str] | None:
        """Each table's genesis digest (REMOVED if malformed); None if the table is gone."""
        exists = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chain_genesis'"
        ).fetchone()
        if exists is None:
            return None
        with lenient_text(self._conn):
            rows = self._conn.execute("SELECT table_name, digest FROM chain_genesis").fetchall()
        return {
            name: digest if isinstance(digest, str) and HEX64.fullmatch(digest) else REMOVED
            for name, digest in rows
            if isinstance(name, str)
        }

    def _make_genesis(self, key: IntegrityKey | None) -> dict[str, str]:
        """Begin the chain: a genesis for every table, or only the empty ones.

        Once this folder's log was chained, a genesis over rows that exist
        would bless whatever was done to them, so those tables are left
        without one and reported removed. An empty table always gets one.
        """
        filled = [t for t in CHAINED_TABLES if self._has_rows(t)]
        folder = self._data_dir
        ask = self._keychain_usable
        removed = bool(filled) and folder is not None and chain_was_begun(folder, ask)
        if removed:
            log.warning(
                "audit chain markers are gone from a log that was chained; not remade",
                extra={"extra_fields": {"tables": filled}},
            )
        elif folder is not None:
            record_chain_begun(folder, ask)
        now = time.time()
        made: dict[str, str] = {}
        for table in CHAINED_TABLES:
            if removed and table in filled:
                continue
            through, digest, _ = self.pre_chain_digest(table, None)
            mac = sign(key, genesis_message(table, through, digest)) if key else None
            self._conn.execute(
                "INSERT INTO chain_genesis (table_name, through_rowid, digest, mac,"
                " key_id, created) VALUES (?, ?, ?, ?, ?, ?)",
                (table, through, digest, mac, key.key_id if key else None, now),
            )
            made[table] = digest
        return made

    def _has_rows(self, table: str) -> bool:
        return self._conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None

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
            line = canonical(last, dict(zip(cols, row[1:], strict=True))) + "\n"
            digest.update(line.encode("utf-8", "surrogatepass"))
        return (last if through is None else through), digest.hexdigest(), count

    def head(self, table: str) -> str:
        """The hash a new row in ``table`` links to. Never fails on a stored value."""
        last = self._conn.execute(
            f"SELECT typeof(row_hash), CAST(row_hash AS BLOB) FROM {table}"
            " ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        if last is not None and last[0] != "null":
            if last[0] != "text":
                return REMOVED
            try:
                return bytes(last[1]).decode("utf-8")
            except UnicodeDecodeError:
                return REMOVED
        return (self._genesis or {}).get(table, REMOVED)

    # ── Verifying ──────────────────────────────────────────────────────

    def verify(self) -> ChainReport:
        """Check every genesis and every chained row; stop at the first bad one."""
        from .audit_verify import Verifier

        key = self._signing_key()
        with self._lock:
            # Begin the chain if no insert has yet, so a fresh log verifies.
            self._begin(key)
        ring = known_keys(self._data_dir, key)
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                with lenient_text(self._conn):
                    found = Verifier(self, ring).run()
            finally:
                self._conn.rollback()
        return ChainReport(
            *found,
            key_source=self.key_state(),
            key_file_unreadable=self._key_file_unreadable or ring.file_unreadable,
        )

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
        a column default filled in) and its rowid is known. The savepoint is
        rolled back and the stored values are inserted at that rowid with
        their chain columns.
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
            rowid = int(cur.lastrowid or 0)
            stored = conn.execute(
                f"SELECT {', '.join(cols)} FROM {table} WHERE rowid = ?", (rowid,)
            ).fetchone()
        finally:
            conn.execute("ROLLBACK TO chain_probe")
            conn.execute("RELEASE chain_probe")
        data = dict(zip(cols, stored, strict=True))
        prev = self._chain.head(table)
        digest = row_hash(prev, rowid, data)
        key = self._key
        chain_values = (
            prev,
            digest,
            sign(key, digest) if key else None,
            key.key_id if key else None,
        )
        all_cols = ["rowid", *cols, *CHAIN_COLUMNS]
        conn.execute(
            f"INSERT INTO {table} ({', '.join(all_cols)})"
            f" VALUES ({', '.join('?' * len(all_cols))})",
            (rowid, *data.values(), *chain_values),
        )
        return rowid
