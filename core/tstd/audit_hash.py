"""How an audit row is hashed and signed (TD-5420), and how stored text is read for it.

``row_hash`` is SHA-256 hex of ``prev_hash + "\\n" + canonical JSON``; the
canonical JSON holds the row's rowid (key ``rowid``) and every data column
that is not NULL, keys sorted, no spaces, non-ASCII kept. TEXT, INTEGER and
REAL are a JSON string, int and float; a BLOB is ``{"blob": "<hex>"}``, so
it never hashes like the TEXT of its hex. ``mac`` is
HMAC-SHA256 of ``row_hash``. ``tests/test_audit_chain_format.py`` pins a
fixed vector: changing any of this breaks every stored chain.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from .audit_key import IntegrityKey

#: What a row links to when its table's genesis is gone or its predecessor's
#: hash is not text: recording carries on, and verification reports the break.
REMOVED = "removed"
#: What a row links to when its table's columns are not the ones TST Desk
#: made (``audit_schema``): its rows are not trusted, but still recorded.
SCHEMA_CHANGED = "schema-changed"
#: What a row links to when its table has no genesis and this run could not
#: read where the chain begins (the keychain was locked or failed).
UNANCHORED = "unanchored"
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX16 = re.compile(r"[0-9a-f]{16}")


def canonical(rowid: int, row: Mapping[str, Any]) -> str:
    """The one JSON text hashed for a row: its rowid and its non-NULL columns.

    NULLs are left out, so a column added later (NULL in older rows) leaves
    older rows' hashes as they were. A BLOB is tagged (review round 3, item
    7): untagged, ``SET col = unhex(col)`` changed a value's type unseen.
    """
    data = {k: v for k, v in row.items() if v is not None}
    data["rowid"] = rowid
    return json.dumps(
        data,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=_tagged,
    )


def _tagged(value: object) -> object:
    """What json cannot write itself: a BLOB, tagged so no TEXT hashes like it."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"blob": bytes(value).hex()}
    return str(value)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def row_hash(prev_hash: str, rowid: int, row: Mapping[str, Any]) -> str:
    return _sha(prev_hash + "\n" + canonical(rowid, row))


def sign(key: IntegrityKey, message: str) -> str:
    return hmac.new(key.secret, message.encode("utf-8"), hashlib.sha256).hexdigest()


def mac_matches(key: IntegrityKey, message: str, mac: object) -> bool:
    """Whether ``mac`` is this key's signature; any stored value is safe to pass."""
    if not isinstance(mac, str) or not HEX64.fullmatch(mac):
        return False
    return hmac.compare_digest(sign(key, message), mac)


def genesis_message(table: str, through: int, digest: str) -> str:
    """What a genesis row's MAC covers: moving its bound is detected too."""
    return f"{table}\n{through}\n{digest}"


def _lenient(raw: bytes) -> str:
    # Text that is not UTF-8 is read rather than raised: it then fails its hash.
    return raw.decode("utf-8", "surrogateescape")


@contextmanager
def lenient_text(conn: sqlite3.Connection) -> Iterator[None]:
    """Read any stored text without raising, for the span of a chain read."""
    before = conn.text_factory
    conn.text_factory = _lenient
    try:
        yield
    finally:
        conn.text_factory = before


def rows_digest(
    conn: sqlite3.Connection, table: str, cols: tuple[str, ...], through: int | None
) -> tuple[int, str, int]:
    """Bound, digest and count of ``table``'s rows up to ``through`` (all when None)."""
    where = "" if through is None else f" WHERE rowid <= {int(through)}"
    cur = conn.execute(f"SELECT rowid, {', '.join(cols)} FROM {table}{where} ORDER BY rowid")
    digest = hashlib.sha256()
    last = count = 0
    for row in cur:
        last = int(row[0])
        count += 1
        line = canonical(last, dict(zip(cols, row[1:], strict=True))) + "\n"
        digest.update(line.encode("utf-8", "surrogatepass"))
    return (last if through is None else through), digest.hexdigest(), count
