"""Where the folder key's rows end when the key moves to the keychain (TD-5420, rule B).

When the keychain makes its first key for a folder whose rows ``audit.key``
signed, the folder key stays trusted only for rows up to each table's head
then. The heads are written to ``audit.key-switch-heads`` in the data folder,
and the keychain records the folder key with the SHA-256 of that file
(:func:`tstd.audit_key.kept_text`): the file is too large for a keychain
item on every platform, and the digest makes any change to it plain.

Per table with a genesis, the file holds the genesis's ``through`` and digest,
and the rowid and ``row_hash`` of its newest row then (None with no row after
the genesis). Since every row links to the one before, the head's hash pins
every row up to it: the key left in the folder can sign a row, but cannot
make an earlier one read as written, nor a later one read as the keychain's.

A file that no longer matches the digest (changed, or removed) vouches for
nothing: every row the folder key signed then reads as signed with a key
anyone who can write the folder could have made. Loud, not hidden.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .logging import get_logger

log = get_logger("tstd.audit_switch")

HEADS_FILE = "audit.key-switch-heads"
#: A heads file is under a few kilobytes; one past this is not one TST Desk wrote.
_MAX = 1 << 20


@dataclass(frozen=True)
class Head:
    """One table's chain when the key moved."""

    through: int
    genesis: str
    rowid: int | None
    row_hash: str | None


def _encode(heads: dict[str, Head]) -> bytes:
    data = {t: [h.through, h.genesis, h.rowid, h.row_hash] for t, h in sorted(heads.items())}
    return (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def _table_head(conn: sqlite3.Connection, table: str, through: int, digest: str) -> Head:
    last = conn.execute(
        f"SELECT rowid, row_hash FROM {table} WHERE rowid > ? ORDER BY rowid DESC LIMIT 1",
        (through,),
    ).fetchone()
    if last is None:
        return Head(through, digest, None, None)
    row_hash = last[1] if isinstance(last[1], str) else None
    return Head(through, digest, int(last[0]), row_hash)


def read_heads_now(conn: sqlite3.Connection, tables: Iterable[str]) -> dict[str, Head]:
    """Every table's genesis and newest row as the log holds them now."""
    rows = conn.execute("SELECT table_name, through_rowid, digest FROM chain_genesis").fetchall()
    genesis = {
        r[0]: (r[1], r[2])
        for r in rows
        if isinstance(r[0], str) and isinstance(r[1], int) and isinstance(r[2], str)
    }
    return {t: _table_head(conn, t, *genesis[t]) for t in tables if t in genesis}


def record_heads(data_dir: Path, heads: dict[str, Head]) -> str | None:
    """Write the heads file; its SHA-256, or None (logged) when it cannot be written."""
    body = _encode(heads)
    path = data_dir / HEADS_FILE
    try:
        fd, tmp = tempfile.mkstemp(dir=data_dir, prefix=f".{HEADS_FILE}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(body)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            # Replacing is safe: only the file whose digest the keychain holds counts.
            os.replace(tmp, path)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
    except OSError as exc:
        log.warning(
            "audit switch heads could not be recorded; the key stays where it was this run",
            extra={"extra_fields": {"error": exc.strerror or type(exc).__name__}},
        )
        return None
    return hashlib.sha256(body).hexdigest()


def _head(value: Any) -> Head | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    through, genesis, rowid, row_hash = value
    if not isinstance(through, int) or not isinstance(genesis, str):
        return None
    if rowid is not None and not isinstance(rowid, int):
        return None
    if row_hash is not None and not isinstance(row_hash, str):
        return None
    return Head(through, genesis, rowid, row_hash)


def read_heads(data_dir: Path | None, digest: str) -> dict[str, Head] | None:
    """The heads the keychain pinned, or None when the file is not that file."""
    if data_dir is None:
        return None
    try:
        with (data_dir / HEADS_FILE).open("rb") as f:
            body = f.read(_MAX)
    except OSError:
        return None
    if hashlib.sha256(body).hexdigest() != digest:
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    heads = {t: _head(v) for t, v in data.items() if isinstance(t, str)}
    return {t: h for t, h in heads.items() if h is not None}
