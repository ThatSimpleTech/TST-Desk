"""A keychain whose secret service can be gone, and the logs the TD-5420 key tests start from.

``secret-tool``'s stderr is played through the real Linux lookup
(``keychain_secret_tool.lookup``) and the real classification, from a
runner that never starts a process: the real OS keychain is never touched.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from tests.audit_chain_helpers import FakeKeychain
from tstd import keychain, keychain_secret_tool
from tstd.audit import MIGRATIONS, AuditStore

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
