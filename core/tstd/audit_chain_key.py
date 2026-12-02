"""How a chain finds the key it signs with (TD-5420): rules D and C in order.

1. The key is resolved (:func:`tstd.audit_key.resolve_key`): a locked, timed
   out, failing or absent secret service never makes ``audit.key`` (rule D).
2. A run that cannot sign opens an outage window before its first row; one
   that can closes any open window (rule C, :mod:`tstd.audit_key_store`).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .audit_key import Answer, IntegrityKey, resolve_key
from .audit_key_file import keychain_keyed
from .audit_key_store import Closing, close_window, open_window, store_unavailable
from .audit_log_now import log_now


@dataclass(frozen=True)
class KeyInfo:
    key: IntegrityKey | None
    file_unreadable: bool
    #: Whether the keychain can be asked again this run (not locked, not
    #: absent), so the chain-begun record may go there.
    keychain_usable: bool
    answer: Answer
    #: The start of the outage this run is in, or None when it can sign.
    outage_since: float | None
    #: No keychain helper was found, and the folder records that the keychain
    #: keyed it, so ``audit.key`` is not used.
    keyed_without_helper: bool = False
    #: The outage window this run closed but could not write yet: audit.db
    #: had no genesis to bind it to (:func:`tstd.audit_key_store.finish_close`).
    closing: Closing | None = None


def acquire(
    conn: sqlite3.Connection, tables: tuple[str, ...], data_dir: Path | None, opened: float
) -> KeyInfo:
    """The key this chain signs with, and the outage window it opened or closed.

    ``opened`` is when the chain's log was opened: an outage it closes ends then.
    """
    found = resolve_key(data_dir)
    if data_dir is None:
        return KeyInfo(None, False, False, found.keychain_answer, None)
    keyed_without_helper = (
        found.key is None and found.keychain_answer == "unavailable" and keychain_keyed(data_dir)
    )
    since: float | None = None
    closing: Closing | None = None
    if store_unavailable(found):
        since = open_window(data_dir, log_now(conn, tables))
    elif found.key is not None:
        closing = close_window(data_dir, found.key, opened, log_now(conn, tables))
    return KeyInfo(
        found.key,
        found.file_unreadable,
        found.keychain_usable,
        found.keychain_answer,
        since,
        keyed_without_helper,
        closing,
    )
