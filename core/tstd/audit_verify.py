"""Walk the audit chain and find the first row that does not hold (TD-5420).

Runs inside one read transaction that :meth:`Chain.verify` opens, so the
writer cannot add rows halfway through a table, and with text read
leniently, so no stored value can make it raise: a malformed value is a
bad row, named. Every table's columns are compared with the expected ones
first; a table that differs is named and none of its rows are read.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .audit_chain import CHAINED_TABLES, BadRow
from .audit_hash import HEX16, HEX64, genesis_message, lenient_text, mac_matches, row_hash
from .audit_key import KeyRing, known_keys
from .audit_key_file import KEYED_FILE, keyed_record_ignored
from .audit_key_store import (
    OUTAGES_FILE,
    Window,
    ignored_lines,
    note_seen,
    outages_file_state,
    windows,
)
from .audit_log_now import log_now
from .audit_report import ChainReport

if TYPE_CHECKING:
    from .audit_chain import Chain
    from .audit_chain_key import KeyInfo

Found = tuple[int, BadRow | None, int, float | None, int]

REMOVED_WHY = "the chain was removed: the marker where it begins is gone"
UNANCHORED_WHY = (
    "the marker where its chain begins is gone, and the OS keychain could not be read "
    "to tell whether this log was chained before"
)
FOLDER_KEY_WHY = (
    "is signed with the data-folder key, which anyone who can write that folder could have made"
)


def _is_hex(value: object, pattern: Any) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


class Verifier:
    """One pass over every table's genesis and chained rows."""

    def __init__(self, chain: Chain, ring: KeyRing, windows: tuple[Window, ...] = ()) -> None:
        self._chain = chain
        # While the keychain holds this folder's key, only keychain keys
        # vouch for rows: a key in the data folder could have been planted
        # there. Without one, the file key counts only where it is the key
        # store (rule D; review round 5, defect 1).
        self._from_keychain = bool(ring.keychain)
        folder = (ring.file,) if ring.file is not None and ring.file_trusted else ()
        trusted = ring.keychain if self._from_keychain else folder
        self._keys = {k.key_id: k for k in trusted}
        distrusted = ring.file is not None and not folder
        self._folder_key_id = ring.file.key_id if distrusted and ring.file else None
        # The log it signed waits to be set aside and the keychain cannot say
        # whether it keyed this folder: its rows are not verified, not a break.
        self._folder_waiting = ring.folder_waiting and not self._from_keychain
        self._windows = windows
        self._used: dict[Window, None] = {}
        self.rows = 0
        self.unsigned = 0
        self.unsigned_outside = 0
        #: The first unsigned row outside every window: (table, rowid; None: its genesis).
        self.first_outside: tuple[str, int | None] | None = None
        self.unsigned_since: float | None = None
        self.unchecked = 0
        #: Of ``unchecked``, rows the waiting folder-key log's key signed.
        self.folder_unchecked = 0
        #: The first row signed with a key not here: (table, rowid; None: its genesis).
        self.first_unchecked: tuple[str, int | None] | None = None

    def outages_used(self) -> tuple[tuple[float, float | None], ...]:
        """The windows unsigned rows fell in, oldest first; an open one after a closed one.

        Review round 4: a closed and an open window with the same start
        compared None with a float and raised.
        """
        used = sorted(self._used, key=lambda w: (w.start, w.end is None, w.end or 0.0))
        return tuple((w.start, w.end) for w in used)

    def _in_window(self, table: str, rowid: int | None, when: Any) -> bool:
        """Whether an outage wrote this row: by its position, never its time (round 3)."""
        if isinstance(when, (int, float)) and not isinstance(when, bool):
            stamp = float(when)
            self.unsigned_since = min(self.unsigned_since or stamp, stamp)
        for window in self._windows:
            if window.covers(table, rowid):
                self._used[window] = None
                return True
        return False

    def _found(self, bad: BadRow | None) -> Found:
        return self.rows, bad, self.unsigned, self.unsigned_since, self.unchecked

    def _changed_table(self, exists: bool) -> BadRow | None:
        # A missing chain_genesis is reported per table, as removed.
        for table in (("chain_genesis",) if exists else ()) + CHAINED_TABLES:
            changed = self._chain.shape(table).changed
            if changed is not None:
                why = (
                    f"its columns are not the ones TST Desk made ({changed}),"
                    " so none of its rows can be trusted"
                )
                return BadRow(table, None, why, whole_table=True)
        return None

    def run(self) -> Found:
        conn = self._chain.conn
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chain_genesis'"
        ).fetchone()
        changed = self._changed_table(exists is not None)
        if changed is not None:
            return self._found(changed)
        rows = (
            conn.execute(
                "SELECT table_name, through_rowid, digest, mac, key_id, created FROM chain_genesis"
            ).fetchall()
            if exists
            else []
        )
        genesis = {r[0]: r[1:] for r in rows if isinstance(r[0], str)}
        for table in CHAINED_TABLES:
            bad = self._table(table, genesis.get(table))
            if bad is not None:
                return self._found(bad)
        return self._found(None)

    def _signature(
        self, table: str, rowid: int | None, message: str, mac: Any, key_id: Any, when: Any
    ) -> BadRow | None:
        if mac is None and key_id is None:
            self.unsigned += 1
            if not self._in_window(table, rowid, when):
                self.unsigned_outside += 1
                self.first_outside = self.first_outside or (table, rowid)
            return None
        if not _is_hex(mac, HEX64) or not _is_hex(key_id, HEX16):
            return BadRow(table, rowid, "has a malformed signature")
        key = self._keys.get(key_id)
        if key is None:
            if key_id == self._folder_key_id and self._folder_waiting:
                self.unchecked += 1
                self.folder_unchecked += 1
                return None
            if key_id == self._folder_key_id:
                return BadRow(table, rowid, FOLDER_KEY_WHY)
            if self._from_keychain:
                return BadRow(table, rowid, "is signed with an integrity key this computer lacks")
            self.unchecked += 1
            self.first_unchecked = self.first_unchecked or (table, rowid)
            return None
        if not mac_matches(key, message, mac):
            return BadRow(table, rowid, "has a signature that does not match its contents")
        return None

    def _table(self, table: str, genesis: tuple[Any, ...] | None) -> BadRow | None:
        if genesis is None:
            why = UNANCHORED_WHY if table in self._chain.unanchored else REMOVED_WHY
            return BadRow(table, None, why)
        through, digest, mac, key_id, created = genesis
        if not isinstance(through, int) or isinstance(through, bool) or not _is_hex(digest, HEX64):
            return BadRow(table, None, "the marker where its chain begins is malformed")
        message = genesis_message(table, through, digest)
        bad = self._signature(table, None, message, mac, key_id, created)
        if bad is not None:
            return bad
        _, actual, count = self._chain.pre_chain_digest(table, through)
        if actual != digest:
            return BadRow(
                table, None, "a row written before the chain began was changed or removed"
            )
        self.rows += count
        return self._rows(table, through, digest)

    def _rows(self, table: str, through: int, prev: str) -> BadRow | None:
        cols = self._chain.data_columns(table)
        cur = self._chain.conn.execute(
            f"SELECT rowid, prev_hash, row_hash, mac, key_id, {', '.join(cols)}"
            f" FROM {table} WHERE rowid > ? ORDER BY rowid",
            (through,),
        )
        for row in cur:
            rowid, prev_hash, digest, mac, key_id = row[:5]
            data = dict(zip(cols, row[5:], strict=True))
            if digest is None or prev_hash is None:
                return BadRow(table, rowid, "has no chain hash: it was added outside TST Desk")
            if not _is_hex(digest, HEX64) or not isinstance(prev_hash, str):
                return BadRow(table, rowid, "has a malformed chain hash")
            if prev_hash != prev:
                return BadRow(
                    table, rowid, "does not follow the row before it: a row was removed or inserted"
                )
            if row_hash(prev_hash, rowid, data) != digest:
                return BadRow(table, rowid, "was changed after it was written")
            when = data.get("ts", data.get("started_at"))
            bad = self._signature(table, rowid, digest, mac, key_id, when)
            if bad is not None:
                return bad
            self.rows += 1
            prev = digest
        return None


def ignored_side_files(folder: Path | None) -> tuple[str, ...]:
    """The audit side files that are not regular files, or too large, so are ignored (round 5)."""
    if folder is None:
        return ()
    found = [OUTAGES_FILE] if outages_file_state(folder) in ("not_regular", "too_large") else []
    return (*found, *([KEYED_FILE] if keyed_record_ignored(folder) else []))


def check(
    chain: Chain, info: KeyInfo, outage_since: float | None, lock: threading.Lock
) -> ChainReport:
    """Verify ``chain`` in one read transaction, with the keys and windows it trusts.

    A run that reads its key from the keychain records that it did, with
    the newest rowids then (what bounds a later outage window, rule C).
    """
    folder = chain.data_dir
    ring = known_keys(folder, info.key, info.store, info.folder_waiting)
    with lock:
        chain.conn.execute("BEGIN")
        try:
            with lenient_text(chain.conn):
                now = log_now(chain.conn, CHAINED_TABLES)
                outage = outage_since is not None
                closing = chain.closing_window
                trusted = windows(folder, ring, outage, now) + ((closing,) if closing else ())
                verifier = Verifier(chain, ring, trusted)
                found = verifier.run()
        finally:
            chain.conn.rollback()
    if info.key is not None and info.key.source == "keychain" and folder is not None:
        note_seen(folder, now)
    return ChainReport(
        *found,
        key_source=info.key.source if info.key is not None else "none",
        key_file_unreadable=info.file_unreadable or ring.file_unreadable,
        key_store=info.store,
        no_secret_service=info.answer == "no_service",
        unavailable_since=outage_since,
        unsigned_outside=verifier.unsigned_outside,
        outages=verifier.outages_used(),
        key_store_note=info.note,
        outage_lines_ignored=ignored_lines(folder),
        folder_key_unchecked=verifier.folder_unchecked,
        side_files_ignored=ignored_side_files(folder),
    )
