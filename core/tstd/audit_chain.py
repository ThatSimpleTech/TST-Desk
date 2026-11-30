"""A hash chain over every audit table (TD-5420).

Each table is its own chain, in rowid order. A row stores:

- ``prev_hash``: the previous row's ``row_hash``, or the table's genesis digest;
- ``row_hash``: SHA-256 hex of ``prev_hash + "\\n" + canonical JSON`` of the
  row: its rowid (key ``rowid``) and every data column that is not NULL
  (every column but ``id``, which is the rowid, and these four);
- ``mac``: HMAC-SHA256 of ``row_hash`` with the integrity key (``audit_key``);
- ``key_id``: which key, as its first 16 hex of SHA-256.

What is hashed is fixed in code (``audit_schema``), never read from the
file: a table whose columns differ from those is reported as changed and
none of its rows are trusted; rows still go into it, linked to the fixed
``schema-changed`` marker.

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

import contextlib
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .audit_chain_key import KeyInfo, acquire
from .audit_hash import (
    HEX64,
    REMOVED,
    UNANCHORED,
    genesis_message,
    lenient_text,
    rows_digest,
    sign,
)
from .audit_insert import ChainTx
from .audit_key import IntegrityKey, KeyStore
from .audit_key_store import Closing, Window, finish_close, open_window
from .audit_log_now import log_now
from .audit_marker import (
    chain_begun_state,
    ensure_keychain_anchor,
    file_anchor_exists,
    record_chain_begun,
)
from .audit_report import BadRow, ChainBroken, ChainReport, KeyState
from .audit_schema import CHAIN_COLUMNS, DATA_COLUMNS, Shape, read_shape
from .logging import get_logger

log = get_logger("tstd.audit_chain")

# The report types live in audit_report; callers import them from here.
__all__ = [
    "CHAINED_TABLES",
    "LATE_TABLES",
    "SCHEMA_V9",
    "V9_TABLES",
    "BadRow",
    "Chain",
    "ChainBroken",
    "ChainReport",
    "KeyState",
]

CHAINED_TABLES: tuple[str, ...] = tuple(DATA_COLUMNS)
#: The tables v9 chained, in the order it altered them: fixed, so the step
#: makes the same SQL however many tables later steps add.
V9_TABLES: tuple[str, ...] = (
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
#: Tables a step after v9 made, with the chain columns from the start: always
#: empty when made, so their genesis covers no row (see :meth:`Chain._late_genesis`).
LATE_TABLES: tuple[str, ...] = tuple(t for t in CHAINED_TABLES if t not in V9_TABLES)
SCHEMA_V9 = "\n".join(
    [f"ALTER TABLE {t} ADD COLUMN {c} TEXT;" for t in V9_TABLES for c in CHAIN_COLUMNS]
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


class Chain:
    """Chained inserts and verification for one connection. Thread-safe."""

    def __init__(
        self, conn: sqlite3.Connection, data_dir: Path | None, key_store: KeyStore = "keychain"
    ) -> None:
        self._conn = conn
        self._data_dir = data_dir
        self._key_store: KeyStore = key_store
        self._lock = threading.Lock()
        self._info: KeyInfo | None = None
        self._opened = time.time()
        self._outage_since: float | None = None
        # Tables left without a genesis because this run could not tell
        # whether the log was chained before (the keychain could not be read).
        self.unanchored: set[str] = set()
        # Per table, the digest its first chained row links to. None until read.
        self._genesis: dict[str, str] | None = None
        # Per table, the newest rowid its genesis covers: a new row after
        # rows that genesis covers links to the genesis, not to them.
        self._through: dict[str, int] = {}
        # Set when a genesis was made for a log never chained: the "chain
        # begun" record is written once that genesis is committed (round 17).
        self._begun_to_record = False
        # The outage window this run closed, until audit.db has a genesis to bind it to.
        self._closing: Closing | None = None

    # ── Key ────────────────────────────────────────────────────────────

    def _key_info(self) -> KeyInfo:
        # Looked up on first use, in the caller's (worker) thread, before any
        # row is written: an outage window opens before the first unsigned row.
        if self._info is None:
            with self._lock:
                info = acquire(
                    self._conn, CHAINED_TABLES, self._data_dir, self._key_store, self._opened
                )
            self._info = info
            self._outage_since = info.outage_since
            self._closing = info.closing
        return self._info

    @property
    def closing_window(self) -> Window | None:
        """The window this run closed and will write once the chain began (round 5)."""
        return self._closing.window if self._closing is not None else None

    def _signing_key(self) -> IntegrityKey | None:
        return self._key_info().key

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
                # A rollback that fails too must not hide why the write failed.
                with contextlib.suppress(sqlite3.Error):
                    self._conn.rollback()
                raise

    def data_columns(self, table: str) -> tuple[str, ...]:
        """The columns hashed besides the rowid: fixed in code, never read from the file."""
        return DATA_COLUMNS[table]

    def shape(self, table: str) -> Shape:
        """``table``'s real columns against the expected ones, read now."""
        return read_shape(self._conn, table)

    def _begin(self, key: IntegrityKey | None) -> None:
        """Read the genesis rows, making them first if the chain has not begun.

        Its own transaction, committed before any chained insert, so a failed
        first insert cannot take the genesis with it. Call with the lock held.
        """
        if self._genesis is not None:
            return
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            # Stored text that is not UTF-8 is read, not raised (round 17): it
            # then fails its hash, and recording goes on.
            with lenient_text(self._conn):
                genesis = self._read_genesis()
                chained = self._any_chained_row()
                fresh = genesis is not None and not genesis and not chained
                if fresh and self.shape("chain_genesis").ok:
                    genesis = self._make_genesis(key)
                elif genesis:
                    genesis.update(self._late_genesis(key, genesis))
            self._conn.commit()
        except BaseException:
            self._begun_to_record = False
            self._conn.rollback()
            raise
        self._genesis = genesis or {}
        folder = self._data_dir
        if folder is None:
            return
        if self._closing is not None and finish_close(
            folder, self._closing, log_now(self._conn, CHAINED_TABLES)
        ):
            self._closing = None
        if self._begun_to_record:
            # Only once the genesis is committed (round 17): recorded before,
            # a full disk or a kill in between left the record without the
            # genesis, and every later start called the log's chain removed.
            self._begun_to_record = False
            record_chain_begun(folder, self._key_info().anchor_in_keychain)
            return
        # A genesis or a chained row says the chain began here: a record lost
        # to a crash just after the genesis commit is written again, and one
        # made while the keychain was locked is copied to it once it can be used.
        if bool(genesis) or chained:
            stored = self._key_info().anchor_in_keychain and ensure_keychain_anchor(folder)
            if not stored and not file_anchor_exists(folder):
                record_chain_begun(folder, False)  # the keychain cannot, or refused (round 18)
        elif self._key_info().anchor_in_keychain and file_anchor_exists(folder):
            ensure_keychain_anchor(folder)

    def _read_genesis(self) -> dict[str, str] | None:
        """Each table's genesis digest (REMOVED if malformed); None if the table is gone."""
        exists = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chain_genesis'"
        ).fetchone()
        if exists is None:
            return None
        with lenient_text(self._conn):
            rows = self._conn.execute(
                "SELECT table_name, digest, through_rowid FROM chain_genesis"
            ).fetchall()
        self._through = {
            name: through
            for name, _, through in rows
            if isinstance(name, str) and isinstance(through, int) and not isinstance(through, bool)
        }
        return {
            name: digest if isinstance(digest, str) and HEX64.fullmatch(digest) else REMOVED
            for name, digest, _ in rows
            if isinstance(name, str)
        }

    def _make_genesis(self, key: IntegrityKey | None) -> dict[str, str]:
        """Begin the chain: a genesis for every table, only the empty ones, or none.

        Once this folder's log was chained, a genesis over rows that exist
        would bless whatever was done to them, so those tables are left
        without one and reported removed; the empty ones get one. When the
        record of that cannot be read this run (unknown), no genesis is
        made at all, not even for an empty table (review round 3, item 3):
        the first run that can read it makes them all, over every row then
        present, or none over rows if it says the log was chained. A log
        with no rows needs no record to begin. A table whose columns
        changed never gets one.
        """
        intact = [t for t in CHAINED_TABLES if self.shape(t).ok]
        filled = [t for t in intact if self._has_rows(t)]
        folder = self._data_dir
        state = "never"
        if filled and folder is not None:
            state = chain_begun_state(folder, self._key_info().answer)
        if state == "never":
            # Recorded by _begin once this genesis is committed (round 17).
            self._begun_to_record = folder is not None
        else:
            if state == "unknown" and folder is not None:
                self.unanchored.update(intact)
                self._outage_since = self._outage_since or open_window(
                    folder, log_now(self._conn, CHAINED_TABLES)
                )
                log.warning(
                    "audit chain not begun: the OS keychain could not say whether this log"
                    " was chained before",
                    extra={"extra_fields": {"tables": filled}},
                )
                return {}
            log.warning(
                "audit chain markers are gone from a log that was chained, or may have been;"
                " not remade",
                extra={"extra_fields": {"tables": filled, "record": state}},
            )
        now = time.time()
        made: dict[str, str] = {}
        for table in intact:
            if state != "never" and table in filled:
                continue
            made[table] = self._insert_genesis(table, key, now)
        return made

    def _late_genesis(self, key: IntegrityKey | None, genesis: dict[str, str]) -> dict[str, str]:
        """A signed genesis for each table a later step added (v10: ``approvals``), while empty.

        A log chained before the step has none for it. The step makes it empty,
        so its genesis covers no row; one with rows and none is left reported
        removed. No new gap: emptying it is removing its newest rows, which the
        chain does not claim to detect, genesis or not.
        """
        if not self.shape("chain_genesis").ok:
            return {}
        made: dict[str, str] = {}
        now = time.time()
        for table in LATE_TABLES:
            if table in genesis or not self.shape(table).ok or self._has_rows(table):
                continue
            made[table] = self._insert_genesis(table, key, now)
        return made

    def _insert_genesis(self, table: str, key: IntegrityKey | None, now: float) -> str:
        through, digest, _ = self.pre_chain_digest(table, None)
        mac = sign(key, genesis_message(table, through, digest)) if key else None
        self._conn.execute(
            "INSERT INTO chain_genesis (table_name, through_rowid, digest, mac,"
            " key_id, created) VALUES (?, ?, ?, ?, ?, ?)",
            (table, through, digest, mac, key.key_id if key else None, now),
        )
        self._through[table] = through
        return digest

    def _has_rows(self, table: str) -> bool:
        return self._conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None

    def _any_chained_row(self) -> bool:
        """Whether a table has a chain that did not start at the unanchored marker.

        Rows a run that could not read the anchor wrote begin at
        ``unanchored``: they wait for the genesis the next run makes.
        """
        return any(
            self._conn.execute(
                f"SELECT prev_hash FROM {t} WHERE row_hash IS NOT NULL ORDER BY rowid LIMIT 1"
            ).fetchone()
            not in (None, (UNANCHORED,))
            for t in CHAINED_TABLES
            if {"row_hash", "prev_hash"} <= self.shape(t).insertable
        )

    def pre_chain_digest(self, table: str, through: int | None) -> tuple[int, str, int]:
        """Bound, digest and count of rows up to ``through`` (all when None), a line each."""
        return rows_digest(self._conn, table, self.data_columns(table), through)

    def head(self, table: str) -> str:
        """The hash a new row in ``table`` links to. Never fails on a stored value.

        Only for a table whose columns are as expected (``Shape.ok``), so
        ``rowid`` is the real one.
        """
        last = self._conn.execute(
            f"SELECT rowid, typeof(row_hash), CAST(row_hash AS BLOB) FROM {table}"
            " ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        through = self._through.get(table)
        covered = last is not None and through is not None and last[0] <= through
        if last is not None and last[1] != "null" and not covered:
            if last[1] != "text":
                return REMOVED
            try:
                return bytes(last[2]).decode("utf-8")
            except UnicodeDecodeError:
                return REMOVED
        missing = UNANCHORED if table in self.unanchored else REMOVED
        return (self._genesis or {}).get(table, missing)

    # ── Verifying ──────────────────────────────────────────────────────

    def verify(self) -> ChainReport:
        """Check every genesis and every chained row; stop at the first bad one."""
        from .audit_verify import check

        info = self._key_info()
        with self._lock:
            # Begin the chain if no insert has yet, so a fresh log verifies.
            self._begin(info.key)
        return check(self, info, self._outage_since, self._lock)

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    @property
    def data_dir(self) -> Path | None:
        return self._data_dir
