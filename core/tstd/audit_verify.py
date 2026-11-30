"""Walk the audit chain and find the first row that does not hold (TD-5420).

Runs inside one read transaction that :meth:`Chain.verify` opens, so the
writer cannot add rows halfway through a table, and with text read
leniently, so no stored value can make it raise: a malformed value is a
bad row, named. Every table's columns are compared with the expected ones
first; a table that differs is named and none of its rows are read.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

from .audit_chain import CHAINED_TABLES, BadRow
from .audit_hash import HEX16, HEX64, genesis_message, lenient_text, mac_matches, row_hash
from .audit_key import KeyRing, known_keys
from .audit_key_store import Window, note_seen, windows
from .audit_report import ChainReport
from .audit_switch import Head, Pinned, log_now, read_heads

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
#: Rule B: a row or genesis at or before the heads pinned when the key moved
#: to the keychain no longer reads as it did then.
SWITCH_WHY = "was changed after the audit key moved to the OS keychain"
#: Finding 5 of review round 3: a head the switch recorded is gone, so the
#: rows before it could have been rewritten with the folder key.
HEAD_REMOVED_WHY = (
    "was removed after the audit key moved to the OS keychain, so the rows the "
    "data-folder key signed before it cannot be trusted"
)
HEADS_GONE_WHY = (
    "is signed with the data-folder key, and the record of which rows that key signed "
    "before the key moved to the OS keychain (audit.key-switch-heads) was changed or removed"
)


def _is_hex(value: object, pattern: Any) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


class Verifier:
    """One pass over every table's genesis and chained rows."""

    def __init__(
        self,
        chain: Chain,
        ring: KeyRing,
        windows: tuple[Window, ...] = (),
        pinned: Pinned | None = None,
    ) -> None:
        self._chain = chain
        # While the keychain holds this folder's key, only keychain keys
        # vouch for rows: a key in the data folder could have been planted
        # there. Only while it cannot be used does the file key count.
        self._from_keychain = bool(ring.keychain)
        trusted = ring.keychain if self._from_keychain else (ring.file,) if ring.file else ()
        self._keys = {k.key_id: k for k in trusted}
        self._folder_key_id = ring.file.key_id if ring.file is not None else None
        # Rule B: the folder key recorded at the switch vouches only for rows
        # up to the heads pinned then (None: that record no longer matches).
        self._kept = ring.kept if self._from_keychain else None
        self._heads: dict[str, Head] | None = pinned.heads if pinned is not None else None
        self._windows = windows
        self._used: dict[Window, None] = {}
        self.rows = 0
        self.unsigned = 0
        self.unsigned_outside = 0
        self.unsigned_since: float | None = None
        self.unchecked = 0

    def outages_used(self) -> tuple[tuple[float, float | None], ...]:
        """The windows unsigned rows fell in, oldest first."""
        return tuple(sorted((w.start, w.end) for w in self._used))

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

    def _kept_covers(self, table: str, rowid: int | None) -> bool:
        head = (self._heads or {}).get(table)
        if head is None:
            return False
        return rowid is None or (head.rowid is not None and rowid <= head.rowid)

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
            return None
        if not _is_hex(mac, HEX64) or not _is_hex(key_id, HEX16):
            return BadRow(table, rowid, "has a malformed signature")
        key = self._keys.get(key_id)
        kept = self._kept
        if key is None and kept is not None and key_id == kept.key.key_id:
            if self._heads is None:
                return BadRow(table, rowid, HEADS_GONE_WHY)
            key = kept.key if self._kept_covers(table, rowid) else None
        if key is None:
            if self._from_keychain and key_id == self._folder_key_id:
                return BadRow(table, rowid, FOLDER_KEY_WHY)
            if self._from_keychain and kept is not None and key_id == kept.key.key_id:
                return BadRow(table, rowid, FOLDER_KEY_WHY)
            if self._from_keychain:
                return BadRow(table, rowid, "is signed with an integrity key this computer lacks")
            self.unchecked += 1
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
        head = (self._heads or {}).get(table)
        if head is not None and (head.through, head.genesis) != (through, digest):
            return BadRow(table, None, SWITCH_WHY)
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
        return self._rows(table, through, digest, head)

    def _rows(self, table: str, through: int, prev: str, head: Head | None) -> BadRow | None:
        cols = self._chain.data_columns(table)
        cur = self._chain.conn.execute(
            f"SELECT rowid, prev_hash, row_hash, mac, key_id, {', '.join(cols)}"
            f" FROM {table} WHERE rowid > ? ORDER BY rowid",
            (through,),
        )
        # Every head the switch recorded must still be there (round 3, finding 5).
        head_seen = head is None or head.rowid is None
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
            if head is not None and rowid == head.rowid:
                if digest != head.row_hash:
                    return BadRow(table, rowid, SWITCH_WHY)
                head_seen = True
            when = data.get("ts", data.get("started_at"))
            bad = self._signature(table, rowid, digest, mac, key_id, when)
            if bad is not None:
                return bad
            self.rows += 1
            prev = digest
        if not head_seen and head is not None:
            return BadRow(table, head.rowid, HEAD_REMOVED_WHY)
        return None


def check(
    chain: Chain, info: KeyInfo, outage_since: float | None, lock: threading.Lock
) -> ChainReport:
    """Verify ``chain`` in one read transaction, with the keys and windows it trusts.

    A run that reads its key from the keychain records that it did, with
    the newest rowids then (what bounds a later outage window, rule C).
    """
    folder = chain.data_dir
    ring = known_keys(folder, info.key, info.store)
    # Rule B: what the switch pinned counts only while the keychain holds the key.
    kept = ring.kept if ring.keychain else None
    pinned = read_heads(folder, kept.heads) if kept is not None else None
    with lock:
        chain.conn.execute("BEGIN")
        try:
            with lenient_text(chain.conn):
                now = log_now(chain.conn, CHAINED_TABLES)
                outage = outage_since is not None
                trusted = windows(
                    folder, ring, outage, now, pinned.windows if pinned else frozenset()
                )
                verifier = Verifier(chain, ring, trusted, pinned)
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
    )
