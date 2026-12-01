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
chain-begun record, ``audit.key`` is there (readable or not), and audit.db's
chain has begun. A folder record that the keychain keyed it
(``audit.keychain-keyed``) is then removed, not obeyed: when the keychain
answers, it decides (review round 5, defect 4). The keychain key is made only after the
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
#: Why a row in a log the folder key signed breaks it: another key signed it.
ANOTHER_KEY = "signed with another key"


def _locked(exc: sqlite3.Error) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def _signed_in(conn: sqlite3.Connection) -> bool | None:
    """Whether audit.db holds a signed genesis or row; None if it cannot tell.

    Signed by any key: a swapped ``audit.key`` must still switch, so its check
    finds the rows another key signed (review round 5). A new log holding only
    unsigned rows is not one the folder key signed (review round 7: a keychain
    that refuses its new key set the new log aside on every start). A lock is
    "cannot tell", never "not begun" (review round 7: read as "not begun", a
    key was minted with the folder log still in place).
    """
    try:
        if conn.execute("SELECT 1 FROM chain_genesis WHERE key_id IS NOT NULL LIMIT 1").fetchone():
            return True
    except sqlite3.Error as exc:
        if _locked(exc):
            return None
    for table in DATA_COLUMNS:
        try:
            if "key_id" not in read_shape(conn, table).insertable:
                continue
            hit = conn.execute(f"SELECT 1 FROM {table} WHERE key_id IS NOT NULL LIMIT 1")
            if hit.fetchone() is not None:
                return True
        except sqlite3.Error as exc:
            if _locked(exc):
                return None
            continue
    return False


def folder_log_here(conn: sqlite3.Connection, data_dir: Path) -> bool | None:
    """``audit.key`` is in the folder and audit.db holds signed rows; None if it cannot tell.

    Reads no keychain.
    """
    path = data_dir / KEY_FILE
    if not (path.exists() or path.is_symlink()):
        return False
    signed = _signed_in(conn)
    if signed is not False:
        return signed
    from .audit_key_store import folder_window_here
    from .audit_log_now import log_now

    _, key = read_key_file(path)
    return key is not None and folder_window_here(data_dir, key.key_id, log_now(conn, DATA_COLUMNS))


def switch_due(conn: sqlite3.Connection, data_dir: Path) -> bool:
    """What the folder says: a log the folder key signed is at audit.db. Reads no keychain.

    "Cannot tell" (a lock) counts as due: the run then mints no key and is an
    outage, the safe side (review round 7).
    """
    if keychain_keyed(data_dir):
        return False
    here = folder_log_here(conn, data_dir)
    return True if here is None else here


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
    closing = close_window(data_dir, key, time.time(), log_now(conn, tables))
    ring = KeyRing((), key, False, True)
    conn.execute("BEGIN")
    try:
        with lenient_text(conn):
            # A table a later step added gets its genesis on a log's next run
            # (Chain._late_genesis); a switch on that run must not call the
            # honest log broken for lacking it (review round 6). Made inside
            # this transaction, which is rolled back: the check writes nothing.
            chain = Chain(conn, None, "data_folder")
            chain._late_genesis(key, chain._read_genesis() or {})
            trusted = windows(data_dir, ring, False, log_now(conn, tables))
            trusted += (closing.window,) if closing is not None else ()
            verifier = Verifier(chain, ring, trusted)
            _, bad, unsigned, _, _ = verifier.run()
    finally:
        conn.rollback()
    head = f"verified with the folder key at {at}"
    if bad is not None:
        return f"{head}{FOLDER_KEY_BROKEN}{_where(bad)}"
    if verifier.first_outside is not None:
        table, rowid = verifier.first_outside
        why = "carries no signature outside any recorded key store outage"
        return f"{head}{FOLDER_KEY_BROKEN}{_where(BadRow(table, rowid, why))}"
    if verifier.first_unchecked is not None:
        # Round 5, defect 5: in a log the folder key signed, every signed row
        # verifies with it; one signed with another key was not checked, so
        # the log is not intact.
        table, rowid = verifier.first_unchecked
        return f"{head}{FOLDER_KEY_BROKEN}{_where(BadRow(table, rowid, ANOTHER_KEY))}"
    if unsigned:
        out = "written while the key store was unavailable"
        return f"{head}: intact ({_rows(unsigned, 'carries', 'carry')} no signature, {out})"
    return f"{head}: intact"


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
        if _locked(exc):
            raise  # a lock: the switch waits for a run that can read it (review round 8)
        # Damage is not "could not run", which means only an unreadable
        # audit.key: what cannot be read cannot be vouched for (review round 8).
        return (
            f"verified with the folder key at {at}{FOLDER_KEY_BROKEN}a page audit.db "
            f"could not read ({said(exc)})"
        )


def switch_why(result: str) -> str:
    """The set-aside note's reason, with the check's result."""
    return f"{FOLDER_KEY_WHY}; {result}"
