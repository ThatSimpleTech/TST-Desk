"""The audit store's step that moves the key from the data folder to the keychain (TD-5420).

:class:`SwitchingStore` sits between :class:`tstd.audit_guard.GuardedStore`
and the keeping store: before the chain first uses its key, a log the
data-folder key signed is checked with that key, set aside as
``audit.db.folder-key-<stamp>`` with the result in its note, and a new log
begun (:mod:`tstd.audit_folder_switch`, review round 4).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .audit_folder_switch import (
    folder_key_check,
    folder_log_here,
    keychain_never_keyed,
    switch_why,
)
from .audit_guard import SET_ASIDE_LOCK, GuardedStore
from .audit_hash import lenient_text
from .audit_key import KeyStore
from .audit_key_file import forget_keychain_keyed, note_keychain_keyed
from .audit_tamper import file_identity, record_note, set_aside_kept
from .logging import get_logger

log = get_logger("tstd.audit_folder_store")


class SwitchingStore(GuardedStore):
    """:class:`GuardedStore` that sets the folder-key log aside when the key moves."""

    def __init__(self, db_path: Path, key_store: KeyStore = "keychain") -> None:
        # Whether this store looked for a log the folder key signed (once a run).
        self._switch_looked = False
        #: How many times this store set a folder-key log aside (review round 8).
        self._switch_count = 0
        super().__init__(db_path, key_store)

    def _ensure_key_store(self) -> None:
        """Set aside the log the folder key signed when the key moves to the keychain.

        Once a run, before the chain first uses its key (its first write or
        check): the folder-key check, the set-aside with its note, a new log
        (:mod:`tstd.audit_folder_switch`). Only with ``audit.key_store:
        keychain``: a data_folder setting rule A ignores is ignored because
        the keychain or the folder already says the keychain keyed it. A
        rename that fails leaves the log in place; the chain then signs
        nothing this run (an outage), and the next run tries again.
        """
        if self._switch_looked or self._key_store != "keychain" or not self._guarded():
            return
        with SET_ASIDE_LOCK:
            if not self._current():
                self._open_path()
            folder = self._db_path.parent
            here = folder_log_here(self._conn, folder)
            if here is None:
                return  # a lock: look again on the next write or check (review round 7)
            self._switch_looked = True
            if not here or not keychain_never_keyed(folder):
                return
            # The keychain answered, so it decides: a folder record that it
            # keyed this folder is not true (review round 5, defect 4).
            forget_keychain_keyed(folder)
            try:
                result = folder_key_check(self._conn, folder)
            except sqlite3.Error:
                self._switch_looked = False  # a lock: look again later (review round 8)
                return
            self._know_sessions()
            identity = self._identity
            self._drop()
            kept = None
            if identity is not None and file_identity(self._live) == identity:
                kept = set_aside_kept(self._live, "folder-key")
            if kept is None:
                log.warning("the audit log the folder key signed could not be set aside")
                self._open_path()
                return
            record_note(folder, kept.name, switch_why(result))
            self._switch_count += 1
            # Moved for good: a later run never sets the new log aside as the
            # folder key's, even if the keychain will not keep its new key.
            note_keychain_keyed(folder)
            self._start_new()

    def _know_sessions(self) -> None:
        """Every chat's start row in the log being set aside, so its later rows have a parent.

        A chat resumed after the switch writes rows that refer to its start
        row; the new log gets that row from here, as after any set-aside.
        """
        try:
            with lenient_text(self._conn):
                rows = self._conn.execute(
                    "SELECT session_id, workspace_path, started_at FROM sessions"
                ).fetchall()
        except sqlite3.Error:
            return
        for sid, path, started in rows:
            usable = isinstance(started, int | float) and not isinstance(started, bool)
            if isinstance(sid, str) and isinstance(path, str) and usable and _utf8(sid):
                self._known_sessions.setdefault(sid, (_writable(path), float(started)))


def _writable(path: str) -> str:
    """A path read leniently, made writable: bytes that are not UTF-8 become U+FFFD.

    Copied as read, a planted one made every later write of that chat fail
    (review round 6); left out, the chat's rows would have no start row. The
    set-aside file keeps the original as evidence.
    """
    return path.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _utf8(*texts: str) -> bool:
    """Whether text read leniently is UTF-8 (no lone surrogates)."""
    try:
        for text in texts:
            text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True
