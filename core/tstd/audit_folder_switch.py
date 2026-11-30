"""The audit key moving from the data folder to the OS keychain (TD-5420).

The manager's decision (review round 4, replacing round 3's in-place
switch): the log the folder key signed is set aside like every other kept
file, so the folder-key era is explained and audited the same way. When a
folder whose log ``audit.key`` signed runs with ``audit.key_store:
keychain`` and the keychain can answer, once, before any row is written:

1. the folder-key chain check runs on audit.db with ``audit.key`` (an open
   outage window is first closed with that key, as any run that can sign
   closes it, so the outage's unsigned rows are inside a window);
2. audit.db, with its ``-wal`` and ``-shm``, is set aside as
   ``audit.db.folder-key-<stamp>`` (0600, never deleted, read for spend and
   both exports; :mod:`tstd.audit_tamper`) and audit.tampered.json records
   the result: ``verified with the folder key at <time>: intact``,
   ``... broken at row N ...``, or why the check could not run (audit.key
   unreadable). The file is set aside either way;
3. a new audit.db begins, its chain beginning with a keychain key.

When: the keychain answers that it holds neither this folder's key nor its
chain-begun record, ``audit.key`` is there (readable or not), the folder
does not record that the keychain keyed it (``audit.keychain-keyed``), and
audit.db's chain has begun. The keychain key is made only after the
set-aside: while such a log is still at audit.db (the rename failed), the
run is an outage (:func:`switch_due`, read by :func:`tstd.audit_key.resolve_key`)
and the chain-begun record stays out of the keychain, so the next run tries
again.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

from .audit_conn import said
from .audit_hash import lenient_text
from .audit_key import chain_begun_account, integrity_key_account, keychain_get
from .audit_key_file import KEY_FILE, IntegrityKey, keychain_keyed, read_key_file
from .audit_report import BadRow
from .audit_schema import DATA_COLUMNS, read_shape
from .audit_tamper import FOLDER_KEY_BROKEN, FOLDER_KEY_WHY
from .logging import get_logger

log = get_logger("tstd.audit_folder_switch")

_COULD_NOT = "not verified with the folder key"


def _chain_begun_in(conn: sqlite3.Connection) -> bool:
    """Whether audit.db holds a genesis or a chained row. Never raises."""
    try:
        if conn.execute("SELECT 1 FROM chain_genesis LIMIT 1").fetchone() is not None:
            return True
    except sqlite3.Error:
        pass
    for table in DATA_COLUMNS:
        try:
            if "row_hash" not in read_shape(conn, table).insertable:
                continue
            hit = conn.execute(f"SELECT 1 FROM {table} WHERE row_hash IS NOT NULL LIMIT 1")
            if hit.fetchone() is not None:
                return True
        except sqlite3.Error:
            continue
    return False


def switch_due(conn: sqlite3.Connection, data_dir: Path) -> bool:
    """What the folder says: a log the folder key signed is at audit.db. Reads no keychain."""
    key = data_dir / KEY_FILE
    if not (key.exists() or key.is_symlink()) or keychain_keyed(data_dir):
        return False
    return _chain_begun_in(conn)


def keychain_never_keyed(data_dir: Path) -> bool:
    """The keychain answers that it holds neither this folder's key nor its chain-begun record.

    False when it holds either, or cannot answer (locked, no secret service,
    failing, or no keychain helper, when ``audit.key`` is the key store).
    """
    if keychain_get(integrity_key_account(data_dir))[0] != "missing":
        return False
    return keychain_get(chain_begun_account(data_dir))[0] == "missing"


def _rows(count: int, one: str, many: str) -> str:
    return f"{count} row {one}" if count == 1 else f"{count} rows {many}"


def _where(bad: BadRow) -> str:
    if bad.whole_table:
        return f"{bad.table} ({bad.why})"
    if bad.rowid is None:
        return f"the start of {bad.table}'s chain ({bad.why})"
    return f"row {bad.rowid} of {bad.table} ({bad.why})"


def _verify(conn: sqlite3.Connection, data_dir: Path, key: IntegrityKey, at: str) -> str:
    from .audit_chain import Chain
    from .audit_key import KeyRing
    from .audit_key_store import close_window, windows
    from .audit_log_now import log_now
    from .audit_verify import Verifier

    tables = tuple(DATA_COLUMNS)
    close_window(data_dir, key, time.time(), log_now(conn, tables))
    ring = KeyRing((), key, False)
    conn.execute("BEGIN")
    try:
        with lenient_text(conn):
            trusted = windows(data_dir, ring, False, log_now(conn, tables))
            verifier = Verifier(Chain(conn, None, "data_folder"), ring, trusted)
            _, bad, unsigned, _, unchecked = verifier.run()
    finally:
        conn.rollback()
    head = f"verified with the folder key at {at}"
    if bad is not None:
        return f"{head}{FOLDER_KEY_BROKEN}{_where(bad)}"
    if verifier.first_outside is not None:
        table, rowid = verifier.first_outside
        why = "carries no signature outside any recorded key store outage"
        return f"{head}{FOLDER_KEY_BROKEN}{_where(BadRow(table, rowid, why))}"
    extra = []
    if unsigned:
        out = "written while the key store was unavailable"
        extra.append(f"{_rows(unsigned, 'carries', 'carry')} no signature, {out}")
    if unchecked:
        extra.append(f"{_rows(unchecked, 'is', 'are')} signed with another key, so not checked")
    return f"{head}: intact" + (f" ({'; '.join(extra)})" if extra else "")


def folder_key_check(conn: sqlite3.Connection, data_dir: Path) -> str:
    """The folder-key chain check, run once at the switch: what the note records. Never raises."""
    at = datetime.now(UTC).isoformat(timespec="seconds")
    state, key = read_key_file(data_dir / KEY_FILE)
    if key is None:
        found = "could not be read" if state == "unreadable" else "is gone"
        return f"{_COULD_NOT}: audit.key {found}, so the chain check could not run at {at}"
    try:
        return _verify(conn, data_dir, key, at)
    except sqlite3.Error as exc:
        return f"{_COULD_NOT}: the chain check could not run at {at} ({said(exc)})"


def switch_why(result: str) -> str:
    """The set-aside note's reason, with the check's result."""
    return f"{FOLDER_KEY_WHY}; {result}"
