"""Shared pieces of the audit chain tests (TD-5420).

Tampering is done the way someone with write access to the data folder
could: a second sqlite connection running raw SQL. The suite's keychain
seams say "unavailable" (conftest), so the key is ``audit.key`` unless a
test installs a :class:`FakeKeychain`.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from tstd import audit as audit_module
from tstd import audit_schema, keychain
from tstd.approval_record import ApprovalDecision, Approver
from tstd.audit import MIGRATIONS, AuditStore
from tstd.audit_chain import CHAINED_TABLES
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_hash import row_hash, sign
from tstd.audit_key import IntegrityKey
from tstd.audit_structure import expected_master


@contextmanager
def as_build(version: int) -> Iterator[None]:
    """Within the block, this process is an older build whose schema stops at ``version``.

    Its migrations and its expected columns both stop there: a build before
    v11 (TD-5423) knew no worker columns (nor ``spawned_runs``), one before
    v12 (TD-5525) no ``turn_key``, so their rows never named them.
    """
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(audit_module, "MIGRATIONS", MIGRATIONS[:version])
        for step, added in audit_schema.LATE_STEPS.items():
            for table, late in added.items() if step > version else ():
                for columns in (audit_schema.DATA_COLUMNS, audit_schema.LATE_COLUMNS):
                    known = tuple(c for c in columns[table] if c not in late)
                    mp.setitem(columns, table, known)
        expected_master.cache_clear()
        try:
            yield
        finally:
            expected_master.cache_clear()


def fill(store: AuditStore) -> None:
    """A row or more in every chained table, with ints where REALs go."""
    store.append_session("s1", "/ws", started_at=1000)
    for i in range(1, 4):
        store.append_turn("s1", i, "brain", tokens=10 * i, cost=0, duration=1, ts=1000 + i)
    asked = ApprovalDecision("c1", "approved", Approver("window"), None, 1009)
    store.append_tool_call(
        "s1", "c1", "shell", {"cmd": "git log"}, "A", "success", "out", 1001, ["git log"], [asked]
    )
    store.append_decision("s1", "B", "read", "judgment", None, ts=1002)
    store.append_model_call("s1", 1, "brain", "m", 5, 0, 5, 0.01, is_classifier=True, ts=1003)
    store.append_judgment("s1", "worker", "d" * 8, "safe", 0.9, 1, 0, True, "A", ts=1004)
    store.append_steer("s1", "m1", "t1", 1, 1, ["c1"], ts=1005)
    store.append_question("s1", "c2", [{"q": "?"}], "answered", [{"a": "y"}], ts=1006)
    store.append_hook_run(
        "s1", "user:pre:1", "user", "pre", "echo", "c1", "ok", 0, "", "", 3, ts=1007
    )
    store.append_network_egress("s1", "c1", "example.com", 443, "1.2.3.4", "allow", "", 1008)


def kept_files(db: Path) -> list[Path]:
    """Each audit.db set aside beside ``db`` (not their -wal and -shm)."""
    found = db.parent.glob(f"{db.name}.tampered-*")
    return sorted(p for p in found if not p.name.endswith(("-wal", "-shm")))


def assert_set_aside(db: Path, what: str, kept: int = 1) -> None:
    """Opening sets the changed database aside, Doctor names it, and recording goes on."""
    store = AuditStore(db)
    try:
        files = kept_files(db)
        assert len(files) == kept, files
        store.append_session("s9", "/ws", 3000.0)
        store.append_turn("s9", 1, "brain", 1, 0.5, 0.1, ts=3001.0)
        assert store._conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] >= 1
        report = store.verify_chain()
        assert report.first_bad is None and report.set_aside, report
        row = audit_doctor_row(report)
        assert row.status == "fail"
        assert files[-1].name in row.detail and what in row.detail, row.detail
    finally:
        store.close()


def count_rows(store: AuditStore) -> int:
    return sum(
        store._conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in CHAINED_TABLES
    )


def raw(path: Path, sql: str) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(sql)
    finally:
        conn.close()


def add_column(path: Path, table: str, decl: str, *, rebuild: bool = False) -> None:
    """``ALTER TABLE … ADD COLUMN`` *decl*, or the same change by a rebuild.

    Newer SQLite refuses to add a column named rowid, _rowid_ or oid with
    ALTER TABLE ("cannot add rowid alias"); a rebuild still makes one, so
    the attack stays tested on every SQLite (CI runs a newer one).
    """
    conn = sqlite3.connect(path)
    try:
        if not rebuild:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {decl}")
                conn.commit()
                return
            except sqlite3.OperationalError as exc:
                if "rowid alias" not in str(exc):
                    raise
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()[0]
        indexes = [
            row[0]
            for row in conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ?"
                " AND sql IS NOT NULL",
                (table,),
            )
        ]
        columns = ", ".join(str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})"))
        rebuilt = f"{table}__rebuilt"
        create = re.sub(
            rf"(CREATE TABLE(?: IF NOT EXISTS)?\s+){re.escape(table)}\b",
            rf"\g<1>{rebuilt}",
            sql,
            count=1,
        )
        create = create.rstrip().removesuffix(")") + f", {decl})"
        # Views over the table (costs) block the rename: drop and recreate them.
        views = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'view'").fetchall()
        script = "".join(f"DROP VIEW {name};" for name, _ in views)
        script += f"{create};"
        script += f"INSERT INTO {rebuilt} ({columns}) SELECT {columns} FROM {table};"
        script += f"DROP TABLE {table};"
        script += f"ALTER TABLE {rebuilt} RENAME TO {table};"
        script += "".join(f"{index};" for index in indexes)
        script += "".join(f"{view_sql};" for _, view_sql in views)
        conn.executescript(script)
    finally:
        conn.close()


def rehash(
    store: AuditStore, db: Path, table: str, from_id: int, key: IntegrityKey | None = None
) -> None:
    """Recompute prev_hash and row_hash from row ``from_id`` on, as a forger would.

    With ``key``, the forger also re-signs each row with it.
    """
    conn = sqlite3.connect(db)
    cols = store._chain.data_columns(table)
    prev = conn.execute(f"SELECT row_hash FROM {table} WHERE id = ?", (from_id - 1,)).fetchone()[0]
    for rowid, *data in conn.execute(
        f"SELECT id, {', '.join(cols)} FROM {table} WHERE id >= ? ORDER BY id", (from_id,)
    ).fetchall():
        digest = row_hash(prev, rowid, dict(zip(cols, data, strict=True)))
        mac, key_id = (sign(key, digest), key.key_id) if key else (None, None)
        if key is None:
            conn.execute(
                f"UPDATE {table} SET prev_hash = ?, row_hash = ? WHERE id = ?",
                (prev, digest, rowid),
            )
        else:
            conn.execute(
                f"UPDATE {table} SET prev_hash = ?, row_hash = ?, mac = ?, key_id = ? WHERE id = ?",
                (prev, digest, mac, key_id, rowid),
            )
        prev = digest
    conn.commit()
    conn.close()


class FakeKeychain:
    """A working OS keychain: one value per account, with optional failures.

    ``fail_reads`` makes the next reads raise a plain KeychainError (a
    transient failure that is not "not found"). ``locked`` makes every call
    raise KeychainLockedError; ``broken`` maps an account prefix to the
    error every read of a matching account raises.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.items: dict[str, str] = {}
        self.stores: list[str] = []
        self.fail_reads = 0
        self.locked = False
        self.broken: dict[str, keychain.KeychainError] = {}

        async def get(account: str) -> str:
            if self.locked:
                raise keychain.KeychainLockedError("locked")
            for prefix, error in self.broken.items():
                if account.startswith(prefix):
                    raise error
            if self.fail_reads:
                self.fail_reads -= 1
                raise keychain.KeychainError("Failed to read keychain: D-Bus hiccup")
            if account not in self.items:
                raise keychain.KeychainNotFound("not found")
            return self.items[account]

        async def put(account: str, value: str) -> None:
            if self.locked:
                raise keychain.KeychainLockedError("locked")
            self.stores.append(account)
            self.items[account] = value

        monkeypatch.setattr("tstd.keychain.get_audit_secret", get)
        monkeypatch.setattr("tstd.keychain.store_audit_secret", put)

    def key_for(self, account_prefix: str) -> str | None:
        found = [v for a, v in self.items.items() if a.startswith(account_prefix)]
        return found[0] if found else None
