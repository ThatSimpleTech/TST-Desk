"""Tamper-evident audit store (TD-901, TD-5420).

Every turn, tool call, decision, and model call is recorded in SQLite at
``<data dir>/audit.db``. A daemon passes its data directory.
:meth:`AuditStore.open_default` is the library path and still uses the
user data directory.

No UPDATE or DELETE statement exists anywhere in tstd (asserted by a
source-level test in ``tests/test_audit.py``), but that is a property of
this code, not of the file: anyone with write access to audit.db can
change it. What makes a change visible is the hash chain
(:mod:`tstd.audit_chain`): every row carries ``prev_hash``, ``row_hash``
and an HMAC, and :meth:`AuditStore.verify_chain` names the first row that
does not hold. It is evidence, not prevention: the newest rows can be
removed unseen, and someone holding the integrity key can rewrite it all.

Secrets are scrubbed with the same redaction patterns as the logs
(:func:`tstd.logging.redact_secrets`) before anything is written —
prime directive §2.2.

The store is synchronous (sqlite3 is blocking I/O). Callers on the event
loop must wrap calls in ``asyncio.to_thread``; the TD-902 writer does.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from .approval_record import ApprovalDecision, ApprovalResult, Approver, ApproverKind
from .audit_chain import SCHEMA_V9
from .audit_keep import KeepingStore
from .audit_ops import Insert, RowsOp, SessionOp, valid_values
from .audit_schema import SCHEMA_V11, SCHEMA_V12
from .logging import redact_secrets, redact_structure, user_data_dir
from .valid_text import valid_text

DecisionClass = Literal["A", "B", "C"]
ToolCallStatus = Literal["success", "error", "refused"]

# ── Schema ─────────────────────────────────────────────────────────────
#
# Schema objects: sessions, turns, tool_calls, decisions, model_calls,
# judgments (TD-708), allowed_calls (TD-5103), steers (TD-5112), questions
# (TD-5121), hook_runs (TD-5134), network_egress (TD-5305), chain_genesis
# (TD-5420, where each table's hash chain begins), approvals (TD-5421) — and
# `costs`, which is a
# VIEW over model_calls, not a table. Rollup rows would duplicate truth in
# a store that can never correct them; a view aggregates on read instead
# (TD-903 queries it).
#
# Timestamps are REAL seconds since the Unix epoch (UTC) — sortable, and
# groupable by local day via datetime(ts, 'unixepoch', 'localtime').

_SCHEMA_V1 = """
CREATE TABLE sessions (
    session_id TEXT PRIMARY KEY,
    workspace_path TEXT NOT NULL,
    started_at REAL NOT NULL
);

CREATE TABLE turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    turn_index INTEGER NOT NULL,
    tier TEXT NOT NULL,
    tokens INTEGER NOT NULL,
    cost REAL NOT NULL,
    duration REAL NOT NULL,
    ts REAL NOT NULL
);
CREATE INDEX idx_turns_session ON turns(session_id, turn_index);

CREATE TABLE tool_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    tool_call_id TEXT NOT NULL,
    name TEXT NOT NULL,
    -- Arguments as JSON, scrubbed through redact_secrets before insert.
    arguments TEXT NOT NULL,
    -- NULL means the static rule table found the call ambiguous (TD-701).
    decision_class TEXT CHECK(decision_class IN ('A', 'B', 'C')),
    -- 'refused' is a boundary refusal — a Class C event the model never ran.
    status TEXT NOT NULL CHECK(status IN ('success', 'error', 'refused')),
    -- sha256 hex of the result output; NULL when there is no result.
    result_hash TEXT,
    ts REAL NOT NULL
);
CREATE INDEX idx_tool_calls_session ON tool_calls(session_id, ts);

CREATE TABLE decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    decision_class TEXT NOT NULL CHECK(decision_class IN ('A', 'B', 'C')),
    what TEXT NOT NULL,
    why TEXT NOT NULL,
    commit_sha TEXT NULL,
    ts REAL NOT NULL
);
CREATE INDEX idx_decisions_session ON decisions(session_id, ts);

CREATE TABLE model_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    -- NULL for decision-classifier calls: they are not part of any turn.
    turn_id INTEGER REFERENCES turns(id),
    tier TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL,
    cached_prompt_tokens INTEGER NOT NULL,
    completion_tokens INTEGER NOT NULL,
    cost REAL NOT NULL,
    is_classifier INTEGER NOT NULL DEFAULT 0 CHECK(is_classifier IN (0, 1)),
    ts REAL NOT NULL
);
CREATE INDEX idx_model_calls_session ON model_calls(session_id);
-- Day rollups group on ts; this index keeps them off a full table scan.
CREATE INDEX idx_model_calls_ts ON model_calls(ts);

CREATE VIEW costs AS
SELECT
    session_id,
    turn_id,
    tier,
    date(datetime(ts, 'unixepoch', 'localtime')) AS day,
    SUM(prompt_tokens) AS prompt_tokens,
    SUM(cached_prompt_tokens) AS cached_prompt_tokens,
    SUM(completion_tokens) AS completion_tokens,
    SUM(CASE WHEN is_classifier = 0 THEN cost ELSE 0 END) AS cost,
    SUM(CASE WHEN is_classifier = 1 THEN cost ELSE 0 END) AS classifier_cost
FROM model_calls
GROUP BY session_id, turn_id, tier, day;
"""

# v2 rebuilds `decisions` so commit_sha is nullable. The first machines
# that ran TD-901 got TEXT NOT NULL; later the source of _SCHEMA_V1 was
# edited in place to TEXT NULL without a new step, so those databases
# stayed NOT NULL and every Class B insert (commit is None) toasted
# audit_write_failed. Editing v1 does not migrate a database already at
# version 1 — this step does. (TD-1412)
_SCHEMA_V2 = """
CREATE TABLE decisions_v2 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    decision_class TEXT NOT NULL CHECK(decision_class IN ('A', 'B', 'C')),
    what TEXT NOT NULL,
    why TEXT NOT NULL,
    commit_sha TEXT NULL,
    ts REAL NOT NULL
);
INSERT INTO decisions_v2 (id, session_id, decision_class, what, why, commit_sha, ts)
    SELECT id, session_id, decision_class, what, why, commit_sha, ts FROM decisions;
DROP TABLE decisions;
ALTER TABLE decisions_v2 RENAME TO decisions;
CREATE INDEX idx_decisions_session ON decisions(session_id, ts);
"""

# v3 adds one row per classifier judgment (TD-708). A judgment is not a
# model call: the row carries the signal digest, the label, and the
# class after fail-toward-B, and it must not store the paths or the
# text that were hashed. Append-only, same as the other tables.
_SCHEMA_V3 = """
CREATE TABLE judgments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    connector TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    label TEXT,
    confidence REAL NOT NULL,
    latency_ms REAL NOT NULL,
    cost REAL NOT NULL,
    cache_hit INTEGER NOT NULL CHECK(cache_hit IN (0, 1)),
    decision_class TEXT NOT NULL CHECK(decision_class IN ('A', 'B', 'C')),
    ts REAL NOT NULL
);
CREATE INDEX idx_judgments_session ON judgments(session_id, ts);
"""

# v4 records which read-only shell list entries let a call run without
# asking (TD-5103): one row per such call, keyed by its tool_calls row,
# "git log, head" for `git log | head`. A call a policy rule, an approval
# or another class default decided has no row. A table of its own, not a
# column, so no tool_calls row is ever rewritten.
_SCHEMA_V4 = """
CREATE TABLE allowed_calls (
    tool_call INTEGER PRIMARY KEY REFERENCES tool_calls(id),
    allowed_by TEXT NOT NULL
);
"""

# v5 records where a message sent mid-turn joined the running turn
# (TD-5112): one row per message. ``turn_index`` is the running turn's,
# the same number its ``turns`` row gets when it completes; ``step`` is
# the model calls that turn had made; ``after_tool_calls`` is the JSON
# list of the tool_call_ids whose results the model read just before it.
# The message text is not stored, as no turn's text is.
_SCHEMA_V5 = """
CREATE TABLE steers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    message_id TEXT NOT NULL,
    into_turn_id TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    step INTEGER NOT NULL,
    after_tool_calls TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE INDEX idx_steers_session ON steers(session_id, ts);
"""

# v6 records each ``ask_user`` call (TD-5121): the questions the agent
# asked and what the person answered, both as scrubbed JSON, with how it
# ended (``answered``, ``declined``, ``stopped``, ``timed_out``,
# ``cancelled``). Unlike a tool result, which is stored as a hash, the
# answer is the decision being recorded, so its text is kept.
_SCHEMA_V6 = """
CREATE TABLE questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    tool_call_id TEXT NOT NULL,
    questions TEXT NOT NULL,
    outcome TEXT NOT NULL
        CHECK(outcome IN ('answered', 'declined', 'stopped', 'timed_out', 'cancelled')),
    answers TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE INDEX idx_questions_session ON questions(session_id, ts);
"""

# v7 records every hook run (TD-5134): which hook (``<source>:<event>:<n>``
# and its command), the tool call it ran for, what it decided, and why.
# Command, reason and context are scrubbed like tool arguments; the
# hook's raw output is not kept, only its decision and the text it gave.
_SCHEMA_V7 = """
CREATE TABLE hook_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    hook_id TEXT NOT NULL,
    source TEXT NOT NULL CHECK(source IN ('user', 'workspace')),
    event TEXT NOT NULL,
    command TEXT NOT NULL,
    tool_call_id TEXT,
    result TEXT NOT NULL
        CHECK(result IN ('ok', 'context', 'block', 'ask', 'error', 'timeout')),
    exit_code INTEGER,
    reason TEXT NOT NULL,
    context TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    ts REAL NOT NULL
);
CREATE INDEX idx_hook_runs_session ON hook_runs(session_id, ts);
"""

# v8 records every connection a sandboxed command asked the egress proxy
# for (TD-5305): the host and port it named, the address dialled, allow or
# deny, and why, keyed to the tool call that ran the command. No traffic
# and no URL path is kept: the proxy sees only the host and port.
_SCHEMA_V8 = """
CREATE TABLE network_egress (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    tool_call_id TEXT NOT NULL,
    host TEXT NOT NULL,
    port INTEGER NOT NULL,
    address TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK(verdict IN ('allow', 'deny')),
    reason TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE INDEX idx_network_egress_session ON network_egress(session_id, ts);
"""

# v10 records who decided each pending approval, and how (TD-5421): the
# outcome, the approver's device kind (tstd.approval_record), the device's
# display name or id where the kind does not say it all, a deny reason
# (scrubbed), and when. Never a token, key, pairing secret or address.
# ``tool_call`` is the tool_calls row it decided, written in the same
# transaction as that row (review round 2): a model that repeats call ids
# (``call_0`` every turn) cannot make it name another call. NULL when no
# call of the session ran under it (a Grok permission whose call is not
# already waiting under its id, a call whose result never came, two calls
# sharing one id: review round 3). A worker's call has its own row since
# v11 (TD-5423), so its approval names that row.
# Chained from the start: the chain columns are in the table, and its
# genesis is made the first time the chain is used (Chain._late_genesis).
_SCHEMA_V10 = """
CREATE TABLE approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    tool_call_id TEXT NOT NULL,
    tool_call INTEGER REFERENCES tool_calls(id),
    outcome TEXT NOT NULL CHECK(outcome IN
        ('approved', 'denied', 'always_allowed', 'skip_all', 'stopped', 'timed_out')),
    approver_kind TEXT NOT NULL CHECK(approver_kind IN
        ('window', 'os_notification', 'cli', 'phone', 'paired_computer', 'remote_token',
         'tst_desk')),
    approver TEXT,
    reason TEXT,
    ts REAL NOT NULL,
    prev_hash TEXT,
    row_hash TEXT,
    mac TEXT,
    key_id TEXT
);
CREATE INDEX idx_approvals_tool_call ON approvals(tool_call);
"""

# SQLite cannot change a CHECK, so the table is made anew and each row goes over as it is:
# its id and its place in the chain are what the row's hash covers.
_SCHEMA_V13 = """
CREATE TABLE approvals_v13 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    tool_call_id TEXT NOT NULL,
    tool_call INTEGER REFERENCES tool_calls(id),
    outcome TEXT NOT NULL CHECK(outcome IN
        ('approved', 'denied', 'always_allowed', 'skip_all', 'stopped', 'timed_out')),
    approver_kind TEXT NOT NULL CHECK(approver_kind IN
        ('window', 'os_notification', 'cli', 'phone', 'paired_computer', 'remote_token',
         'tst_desk', 'telegram')),
    approver TEXT,
    reason TEXT,
    ts REAL NOT NULL,
    prev_hash TEXT,
    row_hash TEXT,
    mac TEXT,
    key_id TEXT
);
INSERT INTO approvals_v13
    SELECT id, session_id, tool_call_id, tool_call, outcome, approver_kind, approver, reason, ts,
           prev_hash, row_hash, mac, key_id
    FROM approvals ORDER BY id;
DROP TABLE approvals;
ALTER TABLE approvals_v13 RENAME TO approvals;
CREATE INDEX idx_approvals_tool_call ON approvals(tool_call);
"""

# Ordered migration steps; index + 1 is the schema version that step
# produces. Every release that changes the schema appends one entry.
MIGRATIONS: tuple[str, ...] = (
    _SCHEMA_V1,
    _SCHEMA_V2,
    _SCHEMA_V3,
    _SCHEMA_V4,
    _SCHEMA_V5,
    _SCHEMA_V6,
    _SCHEMA_V7,
    _SCHEMA_V8,
    # v9 adds prev_hash, row_hash, mac and key_id to every audit table, and
    # chain_genesis (TD-5420). Rows already there keep NULLs; the genesis
    # digest covers them.
    SCHEMA_V9,
    _SCHEMA_V10,
    # v11 adds worker_id and parent_call_id to tool_calls, decisions and
    # model_calls (TD-5423): a delegate, workflow task or checker child's
    # rows say which run wrote them and which call started it; and
    # spawned_runs to tool_calls: the runs a delegate or workflow call
    # started. Rows already there keep NULLs, which the chain leaves out of
    # a row's hash.
    SCHEMA_V11,
    # v12 adds turn_key to turns and model_calls (TD-5525): a call is written
    # when it finishes, before its turn has a row to name.
    SCHEMA_V12,
    # v13 lets approvals name Telegram as where an answer was given (TD-5599).
    _SCHEMA_V13,
)


# ── Scrubbing ──────────────────────────────────────────────────────────
#
# The recursive scrub lives in logging.redact_structure (TD-1405) so the
# audit store and the event pipeline share one implementation.


def _result_hash(output: str | None) -> str | None:
    """SHA-256 hex of the result output, or None when the call produced none."""
    if output is None:
        return None
    return hashlib.sha256(valid_text(output).encode("utf-8")).hexdigest()


# ── Store ──────────────────────────────────────────────────────────────


def _given(**ids: str | None) -> dict[str, str]:
    """Only the ids that are set; the others are left out of the row, so read NULL.

    A child's two ids (TD-5423) and a turn's key (TD-5525).
    """
    return {k: v for k, v in ids.items() if v is not None}


def _approval_values(session_id: str, d: ApprovalDecision) -> dict[str, Any]:
    """An approvals row's values, its texts scrubbed; ``tool_call`` is set by the caller."""
    return {
        "session_id": session_id,
        "tool_call_id": d.tool_call_id,
        "outcome": d.outcome,
        "approver_kind": d.approver.kind,
        "approver": redact_secrets(d.approver.name) if d.approver.name is not None else None,
        "reason": redact_secrets(d.reason) if d.reason is not None else None,
        "ts": d.ts,
    }


def audit_db_path(data_dir: Path | None = None) -> Path:
    """``audit.db`` for a daemon data directory, or the library default.

    ``None`` is ``user_data_dir() / "audit.db"``. A daemon passes its
    directory. :meth:`AuditStore.open_default` is the ``None`` path for
    callers that have no daemon.
    """
    root = data_dir if data_dir is not None else user_data_dir()
    return root / "audit.db"


class AuditStore(KeepingStore):
    """INSERT-only handle over the audit database; every insert is chained.

    Inserts and verification take the chain's lock, so the store is safe
    to call from any thread; the writer still serializes its calls. All
    methods are synchronous — wrap in ``asyncio.to_thread`` from the loop.
    The connection, its structure check and the set-aside of a changed
    database are :class:`tstd.audit_guard.GuardedStore`'s; every write is an
    op (:mod:`tstd.audit_ops`) that lands whole or is kept
    (:mod:`tstd.audit_keep`) (TD-5420).
    """

    def _apply_migrations(self, conn: sqlite3.Connection) -> None:
        self._migrate(conn, MIGRATIONS)

    @classmethod
    def open_default(cls) -> AuditStore:
        """Open the store at the library default, not a daemon data dir."""
        return cls(audit_db_path(None))

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def schema_version(self) -> int:
        """The highest applied migration version."""
        row = self._conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        return int(row[0])

    @staticmethod
    def _migrate(conn: sqlite3.Connection, migrations: Sequence[str]) -> None:
        """Apply any unapplied migrations in order, each in one transaction.

        Idempotent: a database already at the current version gets no
        writes. A failure inside a step rolls that step back and raises —
        the database is never left between versions.
        """
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, applied_at REAL NOT NULL)"
        )
        row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        current = row[0] or 0
        if not isinstance(current, int):
            # A foreign table of that name (review round 6): not ours to migrate.
            raise sqlite3.DatabaseError("schema_migrations holds a version that is not a number")
        for version, sql in enumerate(migrations, start=1):
            if version <= current:
                continue
            # executescript autocommits per statement, so the BEGIN/COMMIT
            # must live inside the script itself for all-or-nothing steps.
            stamp = (
                "INSERT INTO schema_migrations (version, applied_at) "
                f"VALUES ({version}, {time.time()});"
            )
            # IMMEDIATE takes the write lock first, so a second opener waits
            # for this step instead of running it again (TD-5403 review).
            script = f"BEGIN IMMEDIATE;\n{sql}\n{stamp}\nCOMMIT;"
            try:
                conn.executescript(script)
            except sqlite3.Error:
                conn.rollback()
                # Another connection applied this step while this one waited:
                # not damage, nothing to do.
                done = conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE version = ?", (version,)
                ).fetchone()
                if done is None:
                    raise

    def close(self, *, until: float | None = None) -> None:
        """Try the kept ops once, briefly; what cannot be written is lost and noted (round 8).
        After *until* SQLite's log stays beside the file (``sqlite_close.py``)."""
        self._close_keeping(until)

    # ── Appends ────────────────────────────────────────────────────────
    # One row per completed fact. Nothing is ever updated: a tool call is
    # recorded after it resolves, paired with its result, not patched.
    # Every insert goes through the chain (TD-5420), one transaction each.

    def _rows(self, session_id: str, *inserts: Insert) -> int:
        """Write the rows of one fact as one op; see :mod:`tstd.audit_keep`.

        Text that is not valid UTF-8 is replaced first (review round 8).
        """
        session_id = valid_text(session_id)
        clean = tuple(replace(i, values=valid_values(i.values)) for i in inserts)
        return self._write_rows(
            RowsOp(session_id, clean, session=self._known_sessions.get(session_id))
        )

    def _insert(self, table: str, **values: object) -> int:
        return self._rows(str(values["session_id"]), Insert(table, values))

    def append_session(self, session_id: str, workspace_path: str, started_at: float) -> None:
        """Record a session start. An identical row is a no-op.

        The same id with different content raises ``IntegrityError``.
        The stored row is not rewritten. The check and the insert are one
        op, kept whole through a lock (review round 7).
        """
        self._session(
            SessionOp(valid_text(session_id), valid_text(workspace_path), float(started_at), False)
        )

    def record_session_attach(
        self, session_id: str, workspace_path: str, started_at: float
    ) -> None:
        """Insert the start row once. A later attach must not send a new clock.

        Same workspace: the original row stands. A different workspace is
        a conflict and raises, because the stored row cannot be rewritten.
        """
        self._session(
            SessionOp(valid_text(session_id), valid_text(workspace_path), float(started_at), True)
        )

    def _session(self, op: SessionOp) -> None:
        # Known before it lands, so a kept op of this session can write its
        # parent in a new file even if the attach itself is never written.
        self._known_sessions.setdefault(op.session_id, (op.workspace, op.started_at))
        self._write(op)

    def append_turn(
        self,
        session_id: str,
        turn_index: int,
        tier: str,
        tokens: int,
        cost: float,
        duration: float,
        ts: float | None = None,
        turn_key: str | None = None,
    ) -> int:
        """Record a completed turn; returns its row id.

        ``turn_key`` is the key its model calls were written with, each as it
        finished (TD-5525): a set-aside in between leaves calls in the kept
        file and the turn here, and neither names a row id of the other's.
        """
        return self._insert(
            "turns",
            session_id=session_id,
            turn_index=turn_index,
            tier=tier,
            tokens=tokens,
            cost=cost,
            duration=duration,
            ts=ts or time.time(),
            **_given(turn_key=turn_key),
        )

    def append_tool_call(
        self,
        session_id: str,
        tool_call_id: str,
        name: str,
        arguments: Mapping[str, Any],
        decision_class: DecisionClass | None,
        status: ToolCallStatus,
        result_output: str | None = None,
        ts: float | None = None,
        allowed_by: Sequence[str] = (),
        approvals: Sequence[ApprovalDecision] = (),
        worker_id: str | None = None,
        parent_call_id: str | None = None,
        spawned_runs: Sequence[str] = (),
    ) -> int:
        """Record a tool call and its outcome. Arguments are scrubbed first.

        ``worker_id`` and ``parent_call_id`` are set for a child's call
        (TD-5423): which run made it, and the call that started that run.
        ``spawned_runs`` are the runs a ``delegate`` or ``workflow`` call
        started, as the daemon announced them while it ran: what joins a
        run's rows to this one row, since call ids repeat.
        ``allowed_by`` names the read-only shell list entries that let the
        call run without asking (TD-5103). They go in ``allowed_calls`` in
        the same transaction, against this row's id. ``approvals`` are the
        decisions this call waited on (TD-5421, review round 2): each goes in
        ``approvals`` in the same transaction, its ``tool_call`` this row's id.
        """
        from .tools.typed_text import mask_typed_text

        scrubbed = redact_structure(mask_typed_text(name, dict(arguments)))
        values = {
            "session_id": session_id,
            "tool_call_id": tool_call_id,
            "name": name,
            "arguments": json.dumps(scrubbed, ensure_ascii=False, default=str),
            "decision_class": decision_class,
            "status": status,
            "result_hash": _result_hash(result_output),
            "ts": ts or time.time(),
            **_given(worker_id=worker_id, parent_call_id=parent_call_id),
            # NULL, not "", when it started none: left out of the row's hash.
            **({"spawned_runs": " ".join(spawned_runs)} if spawned_runs else {}),
        }

        allowed = (
            (Insert("allowed_calls", {"allowed_by": ", ".join(allowed_by)}, {"tool_call": 0}),)
            if allowed_by
            else ()
        )
        decided = (
            Insert("approvals", _approval_values(session_id, d), {"tool_call": 0})
            for d in approvals
        )
        return self._rows(session_id, Insert("tool_calls", values), *allowed, *decided)

    def append_decision(
        self,
        session_id: str,
        decision_class: DecisionClass,
        what: str,
        why: str,
        commit_sha: str | None,
        ts: float | None = None,
        worker_id: str | None = None,
        parent_call_id: str | None = None,
    ) -> int:
        """Record a classified decision (mirrors the TD-704 ledger entry).

        A child's decision carries its run and parent call (TD-5423).

        ``commit_sha`` is NULL for Class B decisions: the TD-704 rule
        binds Class A to a commit but Class B stands on judgment alone.

        ``what``/``why`` are free text and can quote tool output, so they
        are scrubbed like every other stored string (TD-4802) — this
        insert bypassed the redactor while ``append_tool_call`` scrubbed.
        """
        return self._insert(
            "decisions",
            session_id=session_id,
            decision_class=decision_class,
            what=redact_secrets(what),
            why=redact_secrets(why),
            commit_sha=commit_sha,
            ts=ts or time.time(),
            **_given(worker_id=worker_id, parent_call_id=parent_call_id),
        )

    def append_model_call(
        self,
        session_id: str,
        turn_id: int | None,
        tier: str,
        model: str,
        prompt_tokens: int,
        cached_prompt_tokens: int,
        completion_tokens: int,
        cost: float,
        is_classifier: bool = False,
        ts: float | None = None,
        worker_id: str | None = None,
        parent_call_id: str | None = None,
        turn_key: str | None = None,
    ) -> int:
        """Record one provider call with usage and computed cost; a child's names its run.

        ``turn_key`` is the key of the turn it was made for (TD-5525), whose
        row is written when it completes. ``turn_id`` is that row's id, for a
        turn that already has one.
        """
        return self._insert(
            "model_calls",
            session_id=session_id,
            turn_id=turn_id,
            tier=tier,
            model=model,
            prompt_tokens=prompt_tokens,
            cached_prompt_tokens=cached_prompt_tokens,
            completion_tokens=completion_tokens,
            cost=cost,
            is_classifier=1 if is_classifier else 0,
            ts=ts or time.time(),
            **_given(worker_id=worker_id, parent_call_id=parent_call_id, turn_key=turn_key),
        )

    def append_steer(
        self,
        session_id: str,
        message_id: str,
        into_turn_id: str,
        turn_index: int,
        step: int,
        after_tool_call_ids: Sequence[str],
        ts: float | None = None,
    ) -> int:
        """Record where a message sent mid-turn joined the running turn (TD-5112)."""
        return self._insert(
            "steers",
            session_id=session_id,
            message_id=message_id,
            into_turn_id=into_turn_id,
            turn_index=turn_index,
            step=step,
            after_tool_calls=json.dumps(list(after_tool_call_ids)),
            ts=ts or time.time(),
        )

    def append_question(
        self,
        session_id: str,
        tool_call_id: str,
        questions: Sequence[Mapping[str, Any]],
        outcome: str,
        answers: Sequence[Mapping[str, Any]],
        ts: float | None = None,
    ) -> int:
        """Record an ``ask_user`` call and how the person answered (TD-5121).

        Both sides are scrubbed first, as tool arguments are.
        """
        return self._insert(
            "questions",
            session_id=session_id,
            tool_call_id=tool_call_id,
            questions=json.dumps(redact_structure(list(questions)), ensure_ascii=False),
            outcome=outcome,
            answers=json.dumps(redact_structure(list(answers)), ensure_ascii=False),
            ts=ts or time.time(),
        )

    def append_hook_run(
        self,
        session_id: str,
        hook_id: str,
        source: str,
        event: str,
        command: str,
        tool_call_id: str | None,
        result: str,
        exit_code: int | None,
        reason: str,
        context: str,
        duration_ms: int,
        ts: float | None = None,
    ) -> int:
        """Record one hook run and what it decided (TD-5134), scrubbed."""
        return self._insert(
            "hook_runs",
            session_id=session_id,
            hook_id=hook_id,
            source=source,
            event=event,
            command=redact_secrets(command),
            tool_call_id=tool_call_id,
            result=result,
            exit_code=exit_code,
            reason=redact_secrets(reason),
            context=redact_secrets(context),
            duration_ms=duration_ms,
            ts=ts or time.time(),
        )

    def append_network_egress(
        self,
        session_id: str,
        tool_call_id: str,
        host: str,
        port: int,
        address: str,
        verdict: str,
        reason: str,
        ts: float | None = None,
    ) -> int:
        """Record one egress proxy decision (TD-5305), scrubbed."""
        return self._insert(
            "network_egress",
            session_id=session_id,
            tool_call_id=tool_call_id,
            host=redact_secrets(host),
            port=port,
            address=address,
            verdict=verdict,
            reason=redact_secrets(reason),
            ts=ts or time.time(),
        )

    def append_approval(
        self,
        session_id: str,
        tool_call_id: str,
        outcome: ApprovalResult,
        approver_kind: ApproverKind,
        approver: str | None,
        reason: str | None,
        ts: float | None = None,
    ) -> int:
        """Record who decided a pending approval no tool call row is written with (TD-5421).

        ``approver`` is a device's display name or id, never a token or key;
        it and ``reason`` are scrubbed like every other stored string. Its
        ``tool_call`` is NULL: an approval a call ran under is written with
        that call (:meth:`append_tool_call`), so it names exactly that row.
        """
        decision = ApprovalDecision(
            tool_call_id, outcome, Approver(approver_kind, approver), reason, ts or time.time()
        )
        return self._insert("approvals", **_approval_values(session_id, decision))

    def append_judgment(
        self,
        session_id: str,
        connector: str,
        payload_digest: str,
        label: str | None,
        confidence: float,
        latency_ms: float,
        cost: float,
        cache_hit: bool,
        decision_class: DecisionClass,
        ts: float | None = None,
    ) -> int:
        """Record one classifier judgment.

        ``payload_digest`` is a hash of the classifier signals.  The
        paths and the text that were hashed are not columns — storing
        them would put workspace layout in the audit database.
        """
        return self._insert(
            "judgments",
            session_id=session_id,
            connector=redact_secrets(connector),
            payload_digest=payload_digest,
            label=redact_secrets(label) if label is not None else None,
            confidence=confidence,
            latency_ms=latency_ms,
            cost=cost,
            cache_hit=1 if cache_hit else 0,
            decision_class=decision_class,
            ts=ts or time.time(),
        )
