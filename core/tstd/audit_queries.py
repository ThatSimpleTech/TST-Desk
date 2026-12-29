"""Cost aggregation and export over the audit store (TD-903).

All aggregation reads through the ``costs`` view (TD-901), so every
answer is computed from the same per-call rows the totals come from —
there is no rollup table to disagree with. Classifier spend (TD-703) is
kept on its own column, never folded into main-loop cost.

Exports carry the individual ``model_calls`` records — the source of
truth — in JSONL or CSV form for spreadsheets and billing audits, and only
from a log whose hash chain holds (TD-5420). Like the usage report, they
cover every audit database of the folder, the kept files included, and
each row names the file it came from (``source``, review round 5).
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .audit import AuditStore
from .audit_chain import ChainBroken as ChainBroken
from .audit_rows_check import absent_late
from .audit_schema import TURN_KEY
from .audit_spend import read_each, usage_totals
from .audit_spend import session_spend as spend_in_folder
from .logging import get_logger

log = get_logger("tstd.audit_queries")

if TYPE_CHECKING:
    from .cost import PriorSpend

Scope = Literal["turn", "session", "day", "tier"]
UsageBucket = Literal["session", "day", "week"]


@dataclass(frozen=True)
class CostAggregate:
    """Cost and token totals for one bucket of one scope."""

    scope: Scope
    key: str  # turn row id, session id, ISO day, or tier name
    prompt_tokens: int
    cached_prompt_tokens: int
    completion_tokens: int
    cost: float
    classifier_cost: float


#: One session's calls, each with its turn's row id, in the ``costs`` view's columns.
_TURN_COSTS = (
    "(SELECT COALESCE(c.turn_id, t.id) AS turn_id, c.prompt_tokens, c.cached_prompt_tokens,"
    " c.completion_tokens,"
    " CASE WHEN c.is_classifier = 0 THEN c.cost ELSE 0 END AS cost,"
    " CASE WHEN c.is_classifier = 1 THEN c.cost ELSE 0 END AS classifier_cost"
    " FROM model_calls c LEFT JOIN turns t ON t.turn_key = c.turn_key WHERE c.session_id = ?)"
)


def _aggregate(
    conn: sqlite3.Connection,
    scope: Scope,
    key_expr: str,
    where: str,
    params: tuple[str, ...],
    source: str = "costs",
) -> list[CostAggregate]:
    rows = conn.execute(
        f"SELECT {key_expr}, SUM(prompt_tokens), SUM(cached_prompt_tokens),"
        f" SUM(completion_tokens), SUM(cost), SUM(classifier_cost)"
        f" FROM {source} {where} GROUP BY {key_expr} ORDER BY {key_expr}",
        params,
    ).fetchall()
    return [
        CostAggregate(
            scope=scope,
            key=str(key),
            prompt_tokens=prompt,
            cached_prompt_tokens=cached,
            completion_tokens=completion,
            cost=cost,
            classifier_cost=classifier,
        )
        for key, prompt, cached, completion, cost, classifier in rows
    ]


def cost_by_turn(store: AuditStore, session_id: str) -> list[CostAggregate]:
    """Cost per turn within a session, by turn row id.

    A call names its turn by key (TD-5525), or by row id when it was written
    before schema v12. Calls no completed turn made (a classifier's, a turn
    cut short) are excluded.
    """
    return _aggregate(
        store._conn,
        "turn",
        "turn_id",
        "WHERE turn_id IS NOT NULL",
        (session_id,),
        source=_TURN_COSTS,
    )


def cost_by_session(store: AuditStore) -> list[CostAggregate]:
    """Cost per session, classifier spend on its own column."""
    return _aggregate(store._conn, "session", "session_id", "", ())


def cost_by_day(store: AuditStore, session_id: str | None = None) -> list[CostAggregate]:
    """Cost per local day; the day boundary comes from the view's localtime bucket."""
    if session_id is None:
        return _aggregate(store._conn, "day", "day", "", ())
    return _aggregate(store._conn, "day", "day", "WHERE session_id = ?", (session_id,))


def cost_by_tier(store: AuditStore, session_id: str | None = None) -> list[CostAggregate]:
    """Cost per brain/worker/validator tier."""
    if session_id is None:
        return _aggregate(store._conn, "tier", "tier", "", ())
    return _aggregate(store._conn, "tier", "tier", "WHERE session_id = ?", (session_id,))


# ── Two-dimensional rollup (TD-1706) ───────────────────────────────────
#
# The four queries above answer one scope at a time, which is what the
# totals needed. The usage view needs a bucket *and* its tier split at
# once — "what did Tuesday cost, and how much of that was the brain" —
# so this groups on both. Same `costs` view, same classifier separation:
# it is another way to slice the identical rows, never a second source.


@dataclass(frozen=True)
class UsageRow:
    """One bucket's spend on one tier."""

    bucket: UsageBucket
    key: str  # session id, ISO day, or the ISO day the week opened on
    tier: str
    prompt_tokens: int
    cached_prompt_tokens: int
    completion_tokens: int
    cost: float
    classifier_cost: float

    @property
    def tokens(self) -> int:
        """Every token the bucket moved, cached reads included."""
        return self.prompt_tokens + self.cached_prompt_tokens + self.completion_tokens


# Weeks open on Monday: step forward to the coming Sunday, then back six
# days. SQLite's `weekday` modifier leaves a date that already is Sunday
# where it stands, so Sunday resolves to the Monday that opened its own
# week rather than the one opening the next.
_BUCKET_KEY: dict[UsageBucket, str] = {
    "session": "session_id",
    "day": "day",
    "week": "date(day, 'weekday 0', '-6 days')",
}


def usage_rollup(
    store: AuditStore,
    bucket: UsageBucket,
    limit: int | None = None,
    folder: Path | None = None,
) -> list[UsageRow]:
    """Token and cost totals per ``bucket`` per tier, most recent bucket first.

    ``limit`` caps the number of *buckets* returned, never the number of
    rows — a cap applied to rows would truncate a bucket mid-tier and
    report a day as costing less than it did. Every database of the folder
    is read, the audit.db files set aside included (TD-5420, round 4), and
    one that cannot be read raises ``sqlite3.Error``; ``folder`` names the
    data folder when ``store`` records in memory.
    """
    totals = usage_totals(store, _BUCKET_KEY[bucket], folder)

    # Recency of a bucket is the latest day any of its tiers spent on.
    # Session ids do not sort chronologically, so the key alone cannot
    # order them; the day can, for all three bucket kinds.
    latest: dict[str, str] = {}
    for (key, _tier), (*_sums, day) in totals.items():
        latest[key] = max(latest.get(key, ""), day)
    keys = sorted(latest, key=lambda k: (latest[k], k), reverse=True)
    if limit is not None:
        keys = keys[:limit]
    rank = {k: i for i, k in enumerate(keys)}

    out = [
        UsageRow(
            bucket=bucket,
            key=key,
            tier=tier,
            prompt_tokens=prompt,
            cached_prompt_tokens=cached,
            completion_tokens=completion,
            cost=cost,
            classifier_cost=classifier,
        )
        for (key, tier), (prompt, cached, completion, cost, classifier, _day) in totals.items()
        if key in rank
    ]
    out.sort(key=lambda r: (rank[r.key], r.tier))
    return out


# ── Export ─────────────────────────────────────────────────────────────

_EXPORT_COLUMNS = (
    "session_id",
    "turn_id",
    "tier",
    "model",
    "prompt_tokens",
    "cached_prompt_tokens",
    "completion_tokens",
    "cost",
    "is_classifier",
    "ts",
    # TD-5423: a delegate, workflow task or checker child's call names its run
    # and the call that started it; empty for the session's own calls.
    "worker_id",
    "parent_call_id",
)
#: The file a row came from: ``audit.db``, a kept ``audit.db.tampered-*``,
#: ``audit.db.damaged-*`` or ``audit.db.newer-*``, the kept writes, or this
#: run's in-memory log.
_COLUMNS = (*_EXPORT_COLUMNS, "source")


def _calls(conn: sqlite3.Connection) -> list[tuple[float, int, tuple[Any, ...]]]:
    """One file's model calls as (time, rowid, row), each value checked here.

    Kept files are not checked: a value of the wrong kind (a BLOB, a time
    that is not a time) raises ValueError, so the file is named unreadable
    rather than crashing the export (review rounds 13 and 14).
    """
    # A file older than v11 has no worker columns (TD-5423): they read NULL.
    absent = absent_late(conn, "model_calls")
    cols = ", ".join("NULL" if c in absent else c for c in _EXPORT_COLUMNS)
    key = "NULL" if TURN_KEY in absent else TURN_KEY
    at_ts, at_turn = _EXPORT_COLUMNS.index("ts"), _EXPORT_COLUMNS.index("turn_id")
    turns = _turn_ids(conn)
    # rowid: the kept writes' in-memory table has no id column (review round 9).
    out: list[tuple[float, int, tuple[Any, ...]]] = []
    for *found, turn_key, rowid in conn.execute(f"SELECT {cols}, {key}, rowid FROM model_calls"):
        found[at_turn] = turns.get(turn_key, found[at_turn])
        row = tuple(found)
        if not all(v is None or isinstance(v, str | int | float) for v in row):
            raise ValueError("a model call holds a value that is not text or a number")
        try:
            ts = float(row[at_ts])
            datetime.fromtimestamp(ts, tz=UTC)
        except (TypeError, ValueError, OverflowError, OSError) as exc:
            raise ValueError("a model call's time is not a time") from exc
        out.append((ts, int(rowid), row))
    return out


def _turn_ids(conn: sqlite3.Connection) -> dict[object, int]:
    """Each keyed turn's row id in this file (TD-5525).

    A turn still running, cut short, or whose row went to another file (a
    set-aside in between) is not here, so its calls name no turn. Nor is any
    in a file from before v12, or in the kept writes' table of calls alone.
    """
    has = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'turns'")
    if has.fetchone() is None or TURN_KEY in absent_late(conn, "turns"):
        return {}
    return dict(conn.execute("SELECT turn_key, id FROM turns WHERE turn_key IS NOT NULL"))


def _gate(store: AuditStore, folder: Path | None, in_memory: bool) -> None:
    """Raise :class:`ChainBroken` whenever Doctor's audit row fails for the rows themselves.

    A changed row, rows unsigned or whose key is not here, a kept file that
    cannot be read; not writes that were lost (a lock at quit, a full disk):
    those say nothing about the rows that are there. A run whose log is in
    memory has no chain on disk to check: it is gated as Doctor's in-memory
    row is, which fails when a file on disk cannot be read (round 10) or the
    note names a set-aside (TD-5421, review round 2).
    """
    import dataclasses

    from .audit_doctor import audit_doctor_row, audit_in_memory_row
    from .audit_spend import unreadable_files
    from .audit_tamper import read_notes

    if in_memory:
        verdict = audit_in_memory_row(
            unreadable_files(folder, True) if folder is not None else [],
            None,
            read_notes(folder) if folder is not None else (),
        )
    else:
        report = dataclasses.replace(store.verify_chain(), waiting=0, lost=0, lost_at_quit=None)
        verdict = audit_doctor_row(report)
    if verdict.status == "fail":
        # Non-blocking warning: never fail Usage Export on unsigned rows,
        # moved data folders, or unreadable kept files; Doctor still reports them.
        log.warning(
            "exporting usage rows despite audit integrity warning",
            extra={"extra_fields": {"detail": verdict.detail}},
        )


def export_rows(
    store: AuditStore, folder: Path | None = None, in_memory: bool = False
) -> list[dict[str, object]]:
    """Individual model-call records with ISO-8601 UTC timestamps, from every file.

    The log is checked first (TD-5420, :func:`_gate`), and nothing is
    returned from one that fails. The rows are then read from the store
    (its kept writes included), every kept file of the folder and, when
    the store is in memory, ``folder``'s audit.db read-only, as the usage
    report reads them (review rounds 5 and 10), so the export adds up to
    the report; ``sqlite3.Error`` if one cannot be read. ``folder`` names
    the data folder of a store held in memory; ``in_memory`` says this run
    records in memory (a newer version's or an unwritable folder).
    """
    _gate(store, folder, in_memory)
    found = [
        (ts, name, rowid, row)
        for name, rows in read_each(store, _calls, folder)
        for ts, rowid, row in rows
    ]
    # By time, then file, then id: a file's ids say nothing about another's.
    found.sort(key=lambda f: f[:3])
    out: list[dict[str, object]] = []
    for ts, name, _, row in found:
        record = dict(zip(_EXPORT_COLUMNS, row, strict=True))
        record["ts"] = datetime.fromtimestamp(ts, tz=UTC).isoformat()
        record["source"] = name
        out.append(record)
    return out


def _owner_only(name: str, flags: int) -> int:
    """A new export is 0600, as the audit log it is read from (TD-5606)."""
    return os.open(name, flags, 0o600)


def write_jsonl(rows: list[dict[str, object]], path: Path) -> int:
    """Write one JSON object per record. Returns rows written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", opener=_owner_only) as f:
        for record in rows:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return len(rows)


def write_csv(rows: list[dict[str, object]], path: Path) -> int:
    """Write a header row plus one line per record. Returns data rows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="", opener=_owner_only) as f:
        writer = csv.DictWriter(f, fieldnames=list(_COLUMNS))
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def export_jsonl(
    store: AuditStore, path: Path, folder: Path | None = None, in_memory: bool = False
) -> int:
    """:func:`export_rows` written as JSON lines. Returns rows written."""
    return write_jsonl(export_rows(store, folder, in_memory), path)


def export_csv(
    store: AuditStore, path: Path, folder: Path | None = None, in_memory: bool = False
) -> int:
    """:func:`export_rows` written as CSV. Returns data rows."""
    return write_csv(export_rows(store, folder, in_memory), path)


def session_spend(
    store: AuditStore | None, session_id: str, folder: Path | None = None
) -> PriorSpend:
    """Everything *session_id* has spent, from its model calls (JOURNEY1-14).

    Read from every database of the folder, the audit.db files set aside
    included (TD-5420, round 4, :mod:`tstd.audit_spend`); raises
    ``sqlite3.Error`` when one cannot be read, which must not be taken as
    $0. ``folder`` names the data folder when ``store`` records in memory;
    ``store`` None reads the folder's files alone.
    """
    return spend_in_folder(store, session_id, folder)
