"""Walk the audit chain and find the first row that does not hold (TD-5420).

Runs inside one read transaction that :meth:`Chain.verify` opens, so the
writer cannot add rows halfway through a table.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .audit_chain import CHAINED_TABLES, BadRow, genesis_message, mac_matches, row_hash
from .audit_key import IntegrityKey

if TYPE_CHECKING:
    from .audit_chain import Chain

Found = tuple[int, BadRow | None, int, float | None, int]


class Verifier:
    """One pass over every table's genesis and chained rows."""

    def __init__(self, chain: Chain, keys: list[IntegrityKey], keychain_answered: bool) -> None:
        self._chain = chain
        self._keys = {k.key_id: k for k in keys}
        # A key id nobody has is tampering when the keychain gave its key
        # (every key there is was tried); when it did not answer, the row
        # may be signed with the key it holds, so it is only unchecked.
        self._keychain_answered = keychain_answered
        self.rows = 0
        self.unsigned = 0
        self.unsigned_since: float | None = None
        self.unchecked = 0

    def run(self) -> Found:
        rows = self._chain.conn.execute(
            "SELECT table_name, through_rowid, digest, mac, key_id, created FROM chain_genesis"
        ).fetchall()
        genesis = {str(r[0]): r[1:] for r in rows}
        for table in CHAINED_TABLES:
            bad = self._table(table, genesis.get(table))
            if bad is not None:
                return self.rows, bad, self.unsigned, self.unsigned_since, self.unchecked
        return self.rows, None, self.unsigned, self.unsigned_since, self.unchecked

    def _signature(
        self,
        table: str,
        rowid: int | None,
        message: str,
        mac: str | None,
        key_id: str | None,
        when: Any,
    ) -> BadRow | None:
        if mac is None:
            self.unsigned += 1
            if isinstance(when, (int, float)):
                stamp = float(when)
                self.unsigned_since = min(self.unsigned_since or stamp, stamp)
            return None
        key = self._keys.get(str(key_id))
        if key is None:
            if self._keychain_answered:
                return BadRow(table, rowid, "is signed with an integrity key this computer lacks")
            self.unchecked += 1
            return None
        if not mac_matches(key, message, mac):
            return BadRow(table, rowid, "has a signature that does not match its contents")
        return None

    def _table(self, table: str, genesis: tuple[Any, ...] | None) -> BadRow | None:
        if genesis is None:
            return BadRow(table, None, "the marker where its chain begins was removed")
        through, digest, mac, key_id, created = genesis
        message = genesis_message(table, int(through), str(digest))
        bad = self._signature(table, None, message, mac, key_id, created)
        if bad is not None:
            return bad
        _, actual, count = self._chain.pre_chain_digest(table, int(through))
        if actual != digest:
            return BadRow(
                table, None, "a row written before the chain began was changed or removed"
            )
        self.rows += count
        return self._rows(table, int(through), str(digest))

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
            if prev_hash != prev:
                return BadRow(
                    table, rowid, "does not follow the row before it: a row was removed or inserted"
                )
            if row_hash(prev_hash, data) != digest:
                return BadRow(table, rowid, "was changed after it was written")
            when = data.get("ts", data.get("started_at"))
            bad = self._signature(table, rowid, digest, mac, key_id, when)
            if bad is not None:
                return bad
            self.rows += 1
            prev = digest
        return None
