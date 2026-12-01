"""A keychain whose secret service can be gone, and the logs the TD-5420 key tests start from.

``secret-tool``'s stderr is played through the real Linux lookup
(``keychain_secret_tool.lookup``) and the real classification, from a
runner that never starts a process: the real OS keychain is never touched.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from tests.audit_chain_helpers import FakeKeychain
from tstd import keychain, keychain_secret_tool
from tstd.audit import MIGRATIONS, AuditStore
from tstd.audit_hash import row_hash, sign
from tstd.audit_key import IntegrityKey
from tstd.audit_queries import export_jsonl

NO_SERVICE = b"secret-tool: The name org.freedesktop.secrets was not provided by any .service files"


class Keyring(FakeKeychain):
    """A keychain whose secret service can be gone: then the CLI's own stderr decides."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, stderr: bytes = NO_SERVICE) -> None:
        super().__init__(monkeypatch)
        self.gone = True
        self.asked = 0
        working_get = keychain.get_audit_secret
        working_put = keychain.store_audit_secret

        async def run(args: tuple[str, ...]) -> tuple[int, bytes, bytes]:
            return 1, b"", stderr

        async def get(account: str) -> str:
            self.asked += 1
            if self.gone:
                service = "com.thatsimpletech.tstdesk"
                return await keychain_secret_tool.lookup(service, account, run)
            return await working_get(account)

        async def put(account: str, value: str) -> None:
            self.asked += 1
            if self.gone:
                raise keychain._classify_cli_failure(stderr.decode(), "Failed to store")
            await working_put(account, value)

        monkeypatch.setattr("tstd.keychain.get_audit_secret", get)
        monkeypatch.setattr("tstd.keychain.store_audit_secret", put)


def v8_log(db: Path) -> None:
    """A 0.5.13 log (schema v8, before the chain), with a model call to export."""
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    try:
        AuditStore._migrate(conn, MIGRATIONS[:8])
        conn.execute("INSERT INTO sessions VALUES ('s1', '/ws', 1000.0)")
        conn.execute(
            "INSERT INTO turns (session_id, turn_index, tier, tokens, cost, duration, ts)"
            " VALUES ('s1', 1, 'brain', 10, 0.5, 1.0, 1001.0)"
        )
        conn.execute(
            "INSERT INTO model_calls (session_id, turn_id, tier, model, prompt_tokens,"
            " cached_prompt_tokens, completion_tokens, cost, is_classifier, ts)"
            " VALUES ('s1', 1, 'brain', 'm', 5, 0, 5, 0.5, 0, 1002.0)"
        )
        conn.commit()
    finally:
        conn.close()


def jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def chained(db: Path, monkeypatch: pytest.MonkeyPatch) -> Keyring:
    """A log chained and signed while the keyring ran; then its service is gone."""
    v8_log(db)
    ring = Keyring(monkeypatch)
    ring.gone = False
    store = AuditStore(db)
    try:
        for i in range(2, 5):
            store.append_turn("s1", i, "brain", 1, 0.5, 0.1, ts=1500.0 + i)
        assert store.verify_chain().ok
    finally:
        store.close()
    ring.gone = True
    return ring


def forge(db: Path, store: AuditStore, table: str, from_id: int, key: IntegrityKey | None) -> None:
    """Rehash ``table`` from ``from_id`` on, linking to the row before or the genesis.

    With ``key`` every row is re-signed with it; without, signatures are nulled.
    """
    conn = sqlite3.connect(db)
    try:
        cols = store._chain.data_columns(table)
        before = conn.execute(f"SELECT row_hash FROM {table} WHERE id = ?", (from_id - 1,))
        prev = (before.fetchone() or (None,))[0]
        if prev is None:
            prev = conn.execute(
                "SELECT digest FROM chain_genesis WHERE table_name = ?", (table,)
            ).fetchone()[0]
        for rowid, *data in conn.execute(
            f"SELECT id, {', '.join(cols)} FROM {table} WHERE id >= ? ORDER BY id", (from_id,)
        ).fetchall():
            digest = row_hash(prev, rowid, dict(zip(cols, data, strict=True)))
            mac, key_id = (sign(key, digest), key.key_id) if key else (None, None)
            conn.execute(
                f"UPDATE {table} SET prev_hash = ?, row_hash = ?, mac = ?, key_id = ? WHERE id = ?",
                (prev, digest, mac, key_id, rowid),
            )
            prev = digest
        conn.commit()
    finally:
        conn.close()


def turns(store: AuditStore, *indexes: int) -> None:
    for i in indexes:
        store.append_turn("s1", i, "brain", 1, 0.5, 0.1, ts=time.time())


def all_marked(path: object, word: str | None = None) -> bool:
    """Every record of a usage export is marked, never refused (0.5.14).

    Records of the checked ``audit.db`` carry exactly ``word`` (by default
    the chain check's failure word); any other file's start "not verified".
    """
    import csv
    import json

    from tstd.audit_integrity import CHECK_FAILED, NOT_VERIFIED

    want = CHECK_FAILED if word is None else word
    text = Path(str(path)).read_text()
    try:
        rows = [json.loads(x) for x in text.splitlines()]
    except ValueError:
        rows = list(csv.DictReader(text.splitlines()))
    return bool(rows) and all(
        r["integrity"] == want
        if r["source"] == "audit.db"
        else str(r["integrity"]).startswith(NOT_VERIFIED)
        for r in rows
    )


def marked_not_verified(
    store: AuditStore, tmp_path: Path, match: str, word: str | None = None
) -> None:
    """The usage export never refuses (0.5.14): every row is marked, Doctor names why."""
    import re

    from tstd.audit_doctor import audit_doctor_row

    out = tmp_path / "marked.jsonl"
    export_jsonl(store, out)
    assert all_marked(out, word), out.read_text()
    assert re.search(match, audit_doctor_row(store.verify_chain()).detail)
