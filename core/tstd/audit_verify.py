"""Walk the audit chain and find the first row that does not hold (TD-5420).

Runs inside one read transaction that :meth:`Chain.verify` opens, so the
writer cannot add rows halfway through a table, and with text read
leniently, so no stored value can make it raise: a malformed value is a
bad row, named. Every table's columns are compared with the expected ones
first; a table that differs is named and none of its rows are read.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .audit_chain import CHAINED_TABLES, BadRow
from .audit_hash import HEX16, HEX64, genesis_message, mac_matches, row_hash
from .audit_key import KeyRing

if TYPE_CHECKING:
    from .audit_chain import Chain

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

    def __init__(self, chain: Chain, ring: KeyRing) -> None:
        self._chain = chain
        # While the keychain holds this folder's key, only keychain keys
        # vouch for rows: a key in the data folder could have been planted
        # there. Only while it cannot be used does the file key count.
        self._from_keychain = bool(ring.keychain)
        trusted = ring.keychain if self._from_keychain else (ring.file,) if ring.file else ()
        self._keys = {k.key_id: k for k in trusted}
        self._folder_key_id = ring.file.key_id if ring.file is not None else None
        # The folder key the keychain kept when its own key was first made:
        # it vouches for a table's rows only before the keychain's key signs
        # one there, so a later row signed with it is still caught.
        self._kept = ring.folder_kept if self._from_keychain else None
        self._keychain_signed = False
        self.rows = 0
        self.unsigned = 0
        self.unsigned_since: float | None = None
        self.unchecked = 0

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
            if isinstance(when, (int, float)) and not isinstance(when, bool):
                stamp = float(when)
                self.unsigned_since = min(self.unsigned_since or stamp, stamp)
            return None
        if not _is_hex(mac, HEX64) or not _is_hex(key_id, HEX16):
            return BadRow(table, rowid, "has a malformed signature")
        key = self._keys.get(key_id)
        kept = self._kept
        if key is None and kept is not None and key_id == kept.key_id:
            key = None if self._keychain_signed else kept
        if key is None:
            if self._from_keychain and key_id == self._folder_key_id:
                return BadRow(table, rowid, FOLDER_KEY_WHY)
            if self._from_keychain:
                return BadRow(table, rowid, "is signed with an integrity key this computer lacks")
            self.unchecked += 1
            return None
        if not mac_matches(key, message, mac):
            return BadRow(table, rowid, "has a signature that does not match its contents")
        self._keychain_signed = self._keychain_signed or key is not kept
        return None

    def _table(self, table: str, genesis: tuple[Any, ...] | None) -> BadRow | None:
        self._keychain_signed = False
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
