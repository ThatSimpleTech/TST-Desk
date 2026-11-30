"""How a chain finds the key it signs with (TD-5420): rules A, C and D in order.

1. ``audit.key_store: data_folder`` is honoured only for a folder the OS
   keychain has never keyed (rule A, :func:`tstd.audit_key.data_folder_state`).
   When the keychain answers, it decides (review round 5, defect 4): holding
   neither this folder's key nor its chain-begun record, data_folder applies
   and a folder record saying otherwise is removed. Only when it cannot
   answer does that record (``audit.keychain-keyed``, review round 4, defect
   4) keep data_folder from applying. With neither, and the keychain unable
   to answer, the log decides: a row or genesis signed with any key but ``audit.key``
   shows another key store signed it, so data_folder is ignored; otherwise
   it is used, and Doctor says the keychain could not confirm it.
2. The key is resolved (:func:`tstd.audit_key.resolve_key`). The log the
   folder key signed is set aside before the keychain's first key
   (:mod:`tstd.audit_folder_switch`, run by the store); while it is still at
   audit.db, no key is made and nothing records in the keychain that the
   chain began: that record would tell the next run the keychain already
   knew this folder, and it would mint a key with the folder-key log in place.
3. A run that cannot sign opens an outage window before its first row; one
   that can closes any open window (rule C, :mod:`tstd.audit_key_store`).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .audit_folder_switch import switch_due
from .audit_key import (
    KEY_FILE,
    Answer,
    IntegrityKey,
    KeyStore,
    StoreNote,
    data_folder_state,
    read_key_file,
    resolve_key,
)
from .audit_key_file import forget_keychain_keyed, keychain_keyed
from .audit_key_store import Closing, close_window, open_window, store_unavailable
from .audit_log_now import log_now
from .audit_schema import read_shape
from .logging import get_logger

log = get_logger("tstd.audit_chain")


@dataclass(frozen=True)
class KeyInfo:
    key: IntegrityKey | None
    file_unreadable: bool
    #: Whether the chain-begun record may go to the keychain: it can be asked,
    #: and no log the folder key signed is waiting to be set aside.
    anchor_in_keychain: bool
    answer: Answer
    #: The key store in effect: ``audit.key_store``, unless rule A ignored it.
    store: KeyStore
    note: StoreNote | None
    #: The start of the outage this run is in, or None when it can sign.
    outage_since: float | None
    #: A log ``audit.key`` signed is at audit.db waiting to be set aside, and
    #: this run cannot sign (:func:`tstd.audit_key.known_keys`, round 5).
    folder_waiting: bool = False
    #: The outage window this run closed but could not write yet: audit.db
    #: had no genesis to bind it to (:func:`tstd.audit_key_store.finish_close`).
    closing: Closing | None = None


def _signed_elsewhere(conn: sqlite3.Connection, tables: tuple[str, ...], data_dir: Path) -> bool:
    """Whether a row or genesis carries a signature by a key that is not ``audit.key``."""
    own = read_key_file(data_dir / KEY_FILE)[1]
    own_id = own.key_id if own is not None else ""
    for table in ("chain_genesis", *tables):
        try:
            if "key_id" not in read_shape(conn, table).insertable:
                continue
            hit = conn.execute(
                f"SELECT 1 FROM {table} WHERE key_id IS NOT NULL AND key_id != ? LIMIT 1",
                (own_id,),
            ).fetchone()
        except sqlite3.Error:
            # Unreadable: it cannot show the log was never keyed elsewhere.
            return True
        if hit is not None:
            return True
    return False


def _store_in_effect(
    conn: sqlite3.Connection, tables: tuple[str, ...], data_dir: Path, store: KeyStore
) -> tuple[KeyStore, StoreNote | None]:
    if store != "data_folder":
        return store, None
    state = data_folder_state(data_dir)
    if state == "keyed":
        log.warning("audit.key_store: data_folder ignored: the OS keychain keyed this folder")
        return "keychain", "keyed"
    if state == "never":
        # The keychain answered that it never keyed this folder, so it decides.
        forget_keychain_keyed(data_dir)
        return store, None
    if keychain_keyed(data_dir):
        log.warning("audit.key_store: data_folder ignored: the folder says the keychain keyed it")
        return "keychain", "keyed_here"
    if state == "absent":
        return store, None
    if _signed_elsewhere(conn, tables, data_dir):
        log.warning("audit.key_store: data_folder ignored: the log was signed by another key")
        return "keychain", "signed_elsewhere"
    return store, "unconfirmed"


def acquire(
    conn: sqlite3.Connection,
    tables: tuple[str, ...],
    data_dir: Path | None,
    store: KeyStore,
    opened: float,
) -> KeyInfo:
    """The key this chain signs with, and the outage window it opened or closed.

    ``opened`` is when the chain's log was opened: an outage it closes ends then.
    """
    if data_dir is None:
        found = resolve_key(None, store)
        return KeyInfo(None, False, False, found.keychain_answer, store, None, None)
    folder = data_dir
    store, note = _store_in_effect(conn, tables, folder, store)
    found = resolve_key(folder, store, lambda: switch_due(conn, folder))
    pending = found.key is None and store == "keychain" and switch_due(conn, folder)
    if found.key is None and found.keychain_answer == "unavailable" and keychain_keyed(folder):
        # No keychain helper is left, and the folder records the keychain keyed it.
        note = "keyed_here"
    since: float | None = None
    closing: Closing | None = None
    if store_unavailable(found):
        since = open_window(folder, log_now(conn, tables))
    elif found.key is not None:
        closing = close_window(folder, found.key, opened, log_now(conn, tables))
    return KeyInfo(
        found.key,
        found.file_unreadable,
        found.keychain_usable and not pending,
        found.keychain_answer,
        store,
        note,
        since,
        pending,
        closing,
    )
