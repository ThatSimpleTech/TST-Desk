"""Tests for the append-only audit store (TD-901)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from tstd.audit import MIGRATIONS, AuditStore

TSTD_ROOT = Path(__file__).resolve().parent.parent / "tstd"

# SQL mutation statements. Matches `DELETE FROM x` and `UPDATE x SET ...`
# while ignoring prose like "we never update rows".
_MUTATION_SQL = re.compile(r"\bdelete\s+from\s+\w|\bupdate\s+\w+\s+set\b", re.IGNORECASE)

# Modules that own a different SQLite file and must delete rows from it.
# TD-5129: the session search index is a rebuildable view of the session
# logs, in its own file; a deleted session or a withdrawn reply has to
# leave it. Nothing in it is the audit trail.
# TD-5585: the undo store lists the project's files as they were, in databases
# of its own below ``undo/``; what is older than 30 days has to leave them.
_OWN_DATABASE = {
    "session_index.py",
    "undo_big.py",
    "undo_index.py",
    "undo_pack.py",
    "undo_room.py",
}


@pytest.fixture
def store(tmp_path: Path) -> Iterator[AuditStore]:
    s = AuditStore(tmp_path / "audit.db")
    s.append_session("s1", "/tmp/workspace", started_at=1000.0)
    yield s
    s.close()


# ── Schema ─────────────────────────────────────────────────────────────


def test_schema_has_the_audit_tables(store: AuditStore) -> None:
    """The set grew by judgments (TD-708), allowed_calls (TD-5103), steers (TD-5112)
    and questions (TD-5121), hook_runs (TD-5134) and network_egress (TD-5305).
    TD-5420 adds chain_genesis: where each table's hash chain begins. It is
    insert-only like the rest; its rows are signed, not chained. TD-5421 adds
    approvals: who decided each pending approval."""
    rows = store._conn.execute(
        "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
        " AND name != 'schema_migrations'"
    ).fetchall()
    tables = {name for typ, name in rows if typ == "table"}
    views = {name for typ, name in rows if typ == "view"}
    assert tables == {
        "sessions",
        "turns",
        "tool_calls",
        "decisions",
        "model_calls",
        "judgments",
        "allowed_calls",
        "steers",
        "questions",
        "hook_runs",
        "network_egress",
        "chain_genesis",
        "approvals",
    }
    assert views == {"costs"}


def test_indexes_exist_for_ui_queries(store: AuditStore) -> None:
    rows = store._conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
    names = {r[0] for r in rows}
    assert {
        "idx_turns_session",
        "idx_tool_calls_session",
        "idx_decisions_session",
        "idx_model_calls_session",
        "idx_model_calls_ts",
        "idx_judgments_session",
        "idx_steers_session",
        "idx_questions_session",
    } <= names


def test_wal_mode_enabled(store: AuditStore) -> None:
    mode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"


# ── Append-only ────────────────────────────────────────────────────────


def test_no_update_or_delete_statements_anywhere_in_tstd() -> None:
    """Source-level assertion: the codebase contains no mutation SQL.

    This is what makes the audit trail append-only in fact rather than
    by convention — a `DELETE FROM` or `UPDATE ... SET` in any tstd
    module fails this test.
    """
    offenders: list[str] = []
    for path in sorted(TSTD_ROOT.rglob("*.py")):
        if path.parent == TSTD_ROOT and path.name in _OWN_DATABASE:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if _MUTATION_SQL.search(line):
                offenders.append(f"{path.name}:{lineno}: {line.strip()}")
    assert offenders == []


def test_exempt_modules_never_touch_the_audit_database() -> None:
    """The exemption above covers another file, never ``audit.db``."""
    from tstd.audit import audit_db_path
    from tstd.session_index import INDEX_FILE

    assert audit_db_path(Path("/d")).name != INDEX_FILE
    for name in _OWN_DATABASE:
        source = (TSTD_ROOT / name).read_text(encoding="utf-8")
        assert "audit" not in source.lower()


def test_store_exposes_no_update_methods(store: AuditStore) -> None:
    """TD-5420 adds ``verify_chain``: it reads the log (and may insert the
    chain's genesis rows); it changes no row. ``begin_closing`` (round 8) only
    makes the store wait briefly on a lock from then on. ``was_kept`` (round
    10) only says whether a failed write was kept for retry. ``set_forward``
    (TD-5422) only says where committed rows are copied besides audit.db."""
    public = [m for m in dir(store) if not m.startswith("_")]
    assert public == [
        "append_approval",
        "append_decision",
        "append_hook_run",
        "append_judgment",
        "append_model_call",
        "append_network_egress",
        "append_question",
        "append_session",
        "append_steer",
        "append_tool_call",
        "append_turn",
        "begin_closing",
        "close",
        "db_path",
        "open_default",
        "record_session_attach",
        "schema_version",
        "set_forward",
        "verify_chain",
        "was_kept",
    ]


def _session_rows(store: AuditStore) -> list[tuple[str, str, float]]:
    rows = store._conn.execute(
        "SELECT session_id, workspace_path, started_at FROM sessions ORDER BY session_id"
    ).fetchall()
    return [(str(row[0]), str(row[1]), float(row[2])) for row in rows]


@pytest.mark.parametrize(
    ("workspace", "started_at", "conflicts"),
    [
        ("/tmp/workspace", 1000.0, False),
        ("/elsewhere", 1000.0, True),
        ("/tmp/workspace", 2000.0, True),
    ],
)
def test_append_session_identical_is_a_noop_and_conflict_is_an_error(
    store: AuditStore, workspace: str, started_at: float, conflicts: bool
) -> None:
    """Same fact is not written twice. A different fact is still an error.

    The fixture already inserted ``s1``. A conflict must leave that row
    byte-for-byte, and the connection must still accept a later insert.
    """
    before = _session_rows(store)
    if conflicts:
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            store.append_session("s1", workspace, started_at)
        store.append_turn("s1", 1, "brain", 1, 0.0, 0.1, ts=1000.0)
        assert store._conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 1
    else:
        store.append_session("s1", workspace, started_at)
    assert _session_rows(store) == before


def test_record_session_attach_keeps_the_original_row(store: AuditStore) -> None:
    """Revive samples a new clock. That must not replace the stored start."""
    store.record_session_attach("s-new", "/ws", 10.0)
    store.record_session_attach("s-new", "/ws", 99.0)
    store.record_session_attach("s-new", "/ws", 10.0)
    assert store._conn.execute(
        "SELECT workspace_path, started_at FROM sessions WHERE session_id = 's-new'"
    ).fetchone() == ("/ws", 10.0)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
        store.record_session_attach("s-new", "/other", 99.0)
    assert store._conn.execute(
        "SELECT workspace_path, started_at FROM sessions WHERE session_id = 's-new'"
    ).fetchone() == ("/ws", 10.0)
    # The fixture row is untouched, and the rejected attach did not add one.
    assert [row[0] for row in _session_rows(store)] == ["s-new", "s1"]


# ── Migrations ─────────────────────────────────────────────────────────


def test_fresh_database_migrates_to_current_version(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.db")
    try:
        assert store.schema_version == len(MIGRATIONS)
        rows = store._conn.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert [r[0] for r in rows] == list(range(1, len(MIGRATIONS) + 1))
    finally:
        store.close()


def test_reopen_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "audit.db"
    first = AuditStore(path)
    first.append_session("s1", "/tmp/ws", started_at=1.0)
    first.close()
    second = AuditStore(path)
    try:
        assert second.schema_version == len(MIGRATIONS)
        count = second._conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
        assert count == len(MIGRATIONS)  # no rows re-inserted
        workspaces = second._conn.execute("SELECT workspace_path FROM sessions").fetchall()
        assert workspaces == [("/tmp/ws",)]  # data survived
    finally:
        second.close()


def test_migration_applies_only_missing_steps() -> None:
    """A database at version N gets exactly steps N+1.. on migrate."""
    step1 = "CREATE TABLE t1 (id INTEGER PRIMARY KEY);"
    step2 = "CREATE TABLE t2 (id INTEGER PRIMARY KEY);"
    conn = sqlite3.connect(":memory:")
    AuditStore._migrate(conn, [step1])
    assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 1
    assert conn.execute("SELECT name FROM sqlite_master WHERE name='t2'").fetchone() is None
    AuditStore._migrate(conn, [step1, step2])
    assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 2
    assert conn.execute("SELECT name FROM sqlite_master WHERE name='t2'").fetchone() is not None


def test_failed_migration_rolls_back_atomically() -> None:
    good = "CREATE TABLE t1 (id INTEGER PRIMARY KEY);"
    bad = "INSERT INTO table_that_does_not_exist VALUES (1);"
    conn = sqlite3.connect(":memory:")
    with pytest.raises(sqlite3.Error):
        AuditStore._migrate(conn, [f"{good}\n{bad}"])
    # Neither the table nor the version stamp survived.
    assert conn.execute("SELECT name FROM sqlite_master WHERE name='t1'").fetchone() is None
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 0


def test_v2_database_gains_the_judgments_table() -> None:
    """Schema v3 is the judgments table. A v2 file grows it and nothing else."""
    conn = sqlite3.connect(":memory:")
    try:
        AuditStore._migrate(conn, MIGRATIONS[:2])
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert "judgments" not in names
        AuditStore._migrate(conn, MIGRATIONS)
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert "judgments" in names
        assert "idx_judgments_session" in names
        version = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        assert version is not None
        assert version[0] == len(MIGRATIONS)
    finally:
        conn.close()


def test_append_judgment_stores_digest_label_and_final_class(store: AuditStore) -> None:
    digest = "ab" * 32
    row_id = store.append_judgment(
        "s1",
        "typed",
        digest,
        "A",
        0.5,
        12.0,
        0.25,
        False,
        "B",
        ts=50.0,
    )
    assert row_id == 1
    row = store._conn.execute(
        "SELECT connector, payload_digest, label, confidence, latency_ms, cost,"
        " cache_hit, decision_class, ts FROM judgments"
    ).fetchone()
    assert row == ("typed", digest, "A", 0.5, 12.0, 0.25, 0, "B", 50.0)


def test_append_judgment_redacts_credentials_but_not_the_digest(store: AuditStore) -> None:
    secret = "sk-" + "m" * 24
    digest = "cd" * 32
    store.append_judgment("s1", secret, digest, secret, 1.0, 1.0, 0.0, True, "A", ts=1.0)
    row = store._conn.execute(
        "SELECT connector, payload_digest, label, cache_hit FROM judgments"
    ).fetchone()
    assert row == ("[REDACTED]", digest, "[REDACTED]", 1)
    store._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    blob = store.db_path.read_bytes()
    wal = Path(str(store.db_path) + "-wal")
    if wal.exists():
        blob += wal.read_bytes()
    assert secret.encode() not in blob


def test_judgment_row_requires_a_session(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.db")
    try:
        with pytest.raises(sqlite3.IntegrityError):
            store.append_judgment("missing", "worker", "ab" * 32, None, 0.0, 0.0, 0.0, False, "B")
    finally:
        store.close()


# ── Secret scrubbing (prime directive §2.2) ────────────────────────────


def test_tool_arguments_are_secret_scrubbed(store: AuditStore) -> None:
    # Secrets built dynamically — a key-shaped literal in this file would trip
    # the pre-commit secret scan, which is the control working as intended.
    secret_key = "sk-" + "p" * 24
    github_pat = "github_pat_" + "g" * 40
    aws_key = "AKIA" + "0" * 16
    args = {
        "command": f"curl -H 'Authorization: Bearer {secret_key}' https://api.example.com",
        "nested": {"github": github_pat},
        "list": [aws_key, "plain value"],
    }
    store.append_tool_call(
        session_id="s1",
        tool_call_id="tc1",
        name="shell",
        arguments=args,
        decision_class="C",
        status="refused",
        result_output=None,
    )
    raw = store._conn.execute("SELECT arguments FROM tool_calls").fetchone()[0]
    assert secret_key not in raw
    assert github_pat not in raw
    assert aws_key not in raw
    parsed = json.loads(raw)  # still valid JSON after scrubbing
    assert parsed["list"][0] == "[REDACTED]"
    assert parsed["nested"]["github"] == "[REDACTED]"
    assert parsed["list"][1] == "plain value"
    assert raw.count("[REDACTED]") == 3


def test_arguments_can_never_store_a_known_secret_pattern(store: AuditStore) -> None:
    from tstd.logging import SECRET_PATTERNS

    secrets = [
        ("sk-" + "a" * 24, "with a key-shaped prefix"),
        ("ghp_" + "b" * 38, "prefix"),
        ("-----BEGIN PRIVATE KEY-----", "exact"),
    ]
    for i, (secret, label) in enumerate(secrets):
        store.append_tool_call(
            session_id="s1",
            tool_call_id=f"tc{i}",
            name="fs_write",
            arguments={"note": label, "payload": secret},
            decision_class="A",
            status="success",
        )
    blob = "\n".join(
        r[0] for r in store._conn.execute("SELECT arguments FROM tool_calls").fetchall()
    )
    for pattern in SECRET_PATTERNS:
        assert not pattern.search(blob), f"pattern {pattern.pattern!r} survived in audit rows"


def test_audit_store_matches_log_redaction(store: AuditStore) -> None:
    """The audit path scrubs with the same redactor as the log path."""
    from tstd.logging import redact_secrets

    sample = f"token=sk-{'x' * 30} and key {'AKIA' + '0' * 16}"
    store.append_tool_call(
        session_id="s1",
        tool_call_id="tc-log",
        name="shell",
        arguments={"cmd": sample},
        decision_class=None,
        status="success",
    )
    stored = json.loads(
        store._conn.execute(
            "SELECT arguments FROM tool_calls WHERE tool_call_id='tc-log'"
        ).fetchone()[0]
    )
    assert stored["cmd"] == redact_secrets(sample)


# ── Records ────────────────────────────────────────────────────────────


def test_turn_round_trip(store: AuditStore) -> None:
    row_id = store.append_turn(
        session_id="s1",
        turn_index=0,
        tier="brain",
        tokens=1500,
        cost=0.0042,
        duration=2.5,
        ts=2000.0,
    )
    row = store._conn.execute(
        "SELECT id, session_id, turn_index, tier, tokens, cost, duration, ts FROM turns"
    ).fetchone()
    assert row == (row_id, "s1", 0, "brain", 1500, 0.0042, 2.5, 2000.0)


def test_tool_call_result_hash(store: AuditStore) -> None:
    output = "file contents here"
    store.append_tool_call(
        session_id="s1",
        tool_call_id="tc1",
        name="fs_read",
        arguments={"path": "a.py"},
        decision_class="A",
        status="success",
        result_output=output,
    )
    row = store._conn.execute(
        "SELECT result_hash, status FROM tool_calls WHERE tool_call_id='tc1'"
    ).fetchone()
    assert row[0] == hashlib.sha256(output.encode("utf-8")).hexdigest()
    assert row[1] == "success"


def test_tool_call_without_result_has_null_hash(store: AuditStore) -> None:
    store.append_tool_call(
        session_id="s1",
        tool_call_id="tc2",
        name="fs_write",
        arguments={"path": "AGENTS.md"},
        decision_class="C",
        status="refused",
        result_output=None,
    )
    row = store._conn.execute(
        "SELECT result_hash, decision_class, status FROM tool_calls WHERE tool_call_id='tc2'"
    ).fetchone()
    assert row == (None, "C", "refused")


def test_class_b_decision_stores_a_null_commit(store: AuditStore) -> None:
    """Class B has no checkpoint; a NOT NULL column is the 2026-08-18 toast."""
    store.append_decision(
        session_id="s1",
        decision_class="B",
        what="read README.md",
        why="decision class B requires approval",
        commit_sha=None,
        ts=2500.0,
    )
    row = store._conn.execute("SELECT decision_class, commit_sha FROM decisions").fetchone()
    assert row == ("B", None)


def test_v1_not_null_commit_sha_is_migrated(tmp_path: Path) -> None:
    """A database that ran the original v1 still has TEXT NOT NULL.

    Opening it must rebuild the table (v2) so a Class B NULL insert
    succeeds — the live failure on 2026-08-18.
    """
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    # The whole v1 schema (later steps alter every table, TD-5420), with
    # decisions as the first machines had it.
    AuditStore._migrate(conn, MIGRATIONS[:1])
    conn.executescript(
        """
        DROP INDEX idx_decisions_session;
        DROP TABLE decisions;
        INSERT INTO sessions VALUES ('s1', '/tmp/ws', 1.0);
        CREATE TABLE decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL REFERENCES sessions(session_id),
            decision_class TEXT NOT NULL CHECK(decision_class IN ('A', 'B', 'C')),
            what TEXT NOT NULL,
            why TEXT NOT NULL,
            commit_sha TEXT NOT NULL,
            ts REAL NOT NULL
        );
        INSERT INTO decisions (session_id, decision_class, what, why, commit_sha, ts)
            VALUES ('s1', 'A', 'edited app.py', 'writable_paths', 'abc123', 2.0);
        CREATE INDEX idx_decisions_session ON decisions(session_id, ts);
        """
    )
    conn.close()

    store = AuditStore(path)
    try:
        assert store.schema_version == len(MIGRATIONS)
        notnull = store._conn.execute("PRAGMA table_info(decisions)").fetchall()
        commit_col = next(row for row in notnull if row[1] == "commit_sha")
        assert commit_col[3] == 0, "commit_sha must be nullable after v2"
        kept = store._conn.execute("SELECT decision_class, commit_sha FROM decisions").fetchone()
        assert kept == ("A", "abc123")
        store.append_decision(
            session_id="s1",
            decision_class="B",
            what="read README.md",
            why="judgment",
            commit_sha=None,
        )
        rows = store._conn.execute(
            "SELECT decision_class, commit_sha FROM decisions ORDER BY id"
        ).fetchall()
        assert rows == [("A", "abc123"), ("B", None)]
    finally:
        store.close()


def test_decision_round_trip(store: AuditStore) -> None:
    store.append_decision(
        session_id="s1",
        decision_class="A",
        what="edited src/app.py",
        why="in-workspace edit within writable_paths",
        commit_sha="abc123",
        ts=3000.0,
    )
    row = store._conn.execute(
        "SELECT session_id, decision_class, what, why, commit_sha, ts FROM decisions"
    ).fetchone()
    assert row == (
        "s1",
        "A",
        "edited src/app.py",
        "in-workspace edit within writable_paths",
        "abc123",
        3000.0,
    )


def test_model_call_round_trip_with_classifier_flag(store: AuditStore) -> None:
    turn_id = store.append_turn(
        session_id="s1",
        turn_index=0,
        tier="brain",
        tokens=10,
        cost=0.1,
        duration=1.0,
    )
    store.append_model_call(
        session_id="s1",
        turn_id=turn_id,
        tier="brain",
        model="test-model",
        prompt_tokens=900,
        cached_prompt_tokens=500,
        completion_tokens=100,
        cost=0.01,
        ts=4000.0,
    )
    store.append_model_call(
        session_id="s1",
        turn_id=None,
        tier="worker",
        model="test-model-small",
        prompt_tokens=200,
        cached_prompt_tokens=0,
        completion_tokens=5,
        cost=0.0001,
        is_classifier=True,
        ts=4001.0,
    )
    rows = store._conn.execute(
        "SELECT turn_id, tier, is_classifier FROM model_calls ORDER BY ts"
    ).fetchall()
    assert rows == [(turn_id, "brain", 0), (None, "worker", 1)]


def test_costs_view_aggregates_model_calls(store: AuditStore) -> None:
    """Pre-verifies the data source TD-903's aggregation queries read."""
    turn_id = store.append_turn(
        session_id="s1",
        turn_index=0,
        tier="brain",
        tokens=10,
        cost=0.1,
        duration=1.0,
    )
    store.append_model_call(
        session_id="s1",
        turn_id=turn_id,
        tier="brain",
        model="m",
        prompt_tokens=1000,
        cached_prompt_tokens=200,
        completion_tokens=100,
        cost=0.05,
    )
    store.append_model_call(
        session_id="s1",
        turn_id=turn_id,
        tier="brain",
        model="m",
        prompt_tokens=500,
        cached_prompt_tokens=500,
        completion_tokens=50,
        cost=0.02,
    )
    store.append_model_call(
        session_id="s1",
        turn_id=None,
        tier="worker",
        model="m-small",
        prompt_tokens=100,
        cached_prompt_tokens=0,
        completion_tokens=10,
        cost=0.001,
        is_classifier=True,
    )
    rows = store._conn.execute(
        "SELECT tier, prompt_tokens, cached_prompt_tokens, completion_tokens, cost,"
        " classifier_cost, day FROM costs ORDER BY tier"
    ).fetchall()
    assert len(rows) == 2
    brain, worker = rows
    assert brain[0] == "brain"
    assert (brain[1], brain[2], brain[3]) == (1500, 700, 150)
    assert brain[4] == pytest.approx(0.07)
    assert brain[5] == pytest.approx(0.0)
    assert brain[6] is not None  # day bucket computed
    assert worker[0] == "worker"
    assert worker[4] == pytest.approx(0.0)  # classifier cost stays separate
    assert worker[5] == pytest.approx(0.001)


def test_foreign_keys_enforced(store: AuditStore) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        store.append_turn(
            session_id="no-such-session",
            turn_index=0,
            tier="brain",
            tokens=1,
            cost=0.0,
            duration=0.1,
        )
