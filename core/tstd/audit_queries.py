"""Cost aggregation and export over the audit store (TD-903).

All aggregation reads through the ``costs`` view (TD-901), so every
answer is computed from the same per-call rows the totals come from —
there is no rollup table to disagree with. Classifier spend (TD-703) is
kept on its own column, never folded into main-loop cost.

Exports carry the individual ``model_calls`` records — the source of
truth — in JSONL or CSV form for spreadsheets and billing audits, and never
from a log whose hash chain is broken (TD-5420). Like the usage report, they
cover every audit database of the folder, the kept files included, and
each row names the file it came from (``source``, review round 5) and what
the chain check could say of it (``integrity``, :mod:`tstd.audit_integrity`).
"""

from __future__ import annotations

import csv
import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .audit import AuditStore
from .audit_chain import ChainBroken as ChainBroken  # re-exported: callers and tests
from .audit_conn import is_memory
from .audit_rows_check import absent_late
from .audit_spend import read_each, usage_totals
from .audit_spend import session_spend as spend_in_folder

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


def _aggregate(
    conn: sqlite3.Connection, scope: Scope, key_expr: str, where: str, params: tuple[str, ...]
) -> list[CostAggregate]:
    rows = conn.execute(
        f"SELECT {key_expr}, SUM(prompt_tokens), SUM(cached_prompt_tokens),"
        f" SUM(completion_tokens), SUM(cost), SUM(classifier_cost)"
        f" FROM costs {where} GROUP BY {key_expr} ORDER BY {key_expr}",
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
    """Cost per turn within a session (classifier calls have no turn — excluded)."""
    return _aggregate(
        store._conn,
        "turn",
        "turn_id",
        "WHERE session_id = ? AND turn_id IS NOT NULL",
        (session_id,),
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
#: run's in-memory log. Then the chain check's verdict, ``integrity: verified``
#: or ``integrity: not verified, ...``, for that record's file: a field of
#: every record, last, not a line before them, so a script that read
#: 0.5.13's export by column position reads this one. A record from a file
#: the check did not cover is never "verified" (TD-5420, review finding 7).
#: An empty export has no record, so no integrity value; a broken chain
#: still refuses it.
_COLUMNS = (*_EXPORT_COLUMNS, "source", "integrity")


def _calls(conn: sqlite3.Connection) -> list[tuple[float, int, tuple[Any, ...]]]:
    """One file's model calls as (time, rowid, row), each value checked here.

    Kept files are not checked: a value of the wrong kind (a BLOB, a time
    that is not a time) raises ValueError, so the file is named unreadable
    rather than crashing the export (review rounds 13 and 14).
    """
    # A file older than v11 has no worker columns (TD-5423): they read NULL.
    absent = absent_late(conn, "model_calls")
    cols = ", ".join("NULL" if c in absent else c for c in _EXPORT_COLUMNS)
    at_ts = _EXPORT_COLUMNS.index("ts")
    # rowid: the kept writes' in-memory table has no id column (review round 9).
    out: list[tuple[float, int, tuple[Any, ...]]] = []
    for row in conn.execute(f"SELECT {cols}, rowid FROM model_calls"):
        if not all(v is None or isinstance(v, str | int | float) for v in row):
            raise ValueError("a model call holds a value that is not text or a number")
        try:
            ts = float(row[at_ts])
            datetime.fromtimestamp(ts, tz=UTC)
        except (TypeError, ValueError, OverflowError, OSError) as exc:
            raise ValueError("a model call's time is not a time") from exc
        out.append((ts, int(row[-1]), row))
    return out


def _gate(store: AuditStore, folder: Path | None, in_memory: bool) -> tuple[str, str | None]:
    """The integrity line; :class:`ChainBroken`, with Doctor's words, when the chain is broken.

    By the manager's decision (TD-5420), only a real break refuses: a bad
    link or signature, a removed marker, a log set aside as changed or
    damaged, a kept file that cannot be read, or unsigned rows no key-store
    outage explains. A chain the key store could not verify exports, marked
    not verified (:mod:`tstd.audit_integrity`). Writes that were lost (a lock
    at quit, a full disk) say nothing about the rows that are there. A run
    whose log is in memory has no chain on disk to check.

    Also the source the check covered: ``audit.db``, or None when it covered
    none (a run in memory, or a failed set-aside that left the log in memory).
    """
    import dataclasses

    from .audit_doctor import audit_doctor_row, audit_in_memory_row
    from .audit_integrity import BROKEN, CHANGED, of_in_memory, of_report
    from .audit_spend import unreadable_files
    from .audit_tamper import read_notes

    checked: str | None = None
    if in_memory:
        unreadable = unreadable_files(folder, True) if folder is not None else []
        notes = read_notes(folder) if folder is not None else ()
        verdict = of_in_memory(unreadable, notes)
        detail = audit_in_memory_row(unreadable, None, notes).detail
    else:
        report = dataclasses.replace(store.verify_chain(), waiting=0, lost=0, lost_at_quit=None)
        verdict = of_report(report)
        checked = None if is_memory(store._live) else "audit.db"
        detail = audit_doctor_row(report).detail
    # The usage export never refuses (the manager, for 0.5.14): spend data a
    # 0.5.13 user could always export. Rows that do not verify are marked;
    # Doctor names the cause. The audit export is the record and keeps its
    # own rule. Rows a kept file cannot give up still stop it: they cannot
    # be read at all.
    del detail
    if verdict.refuse:
        return (CHANGED if verdict.text == BROKEN else verdict.text), checked
    return verdict.text, checked


def export_rows(
    store: AuditStore, folder: Path | None = None, in_memory: bool = False
) -> list[dict[str, object]]:
    """Individual model-call records with ISO-8601 UTC timestamps, from every file.

    The log is checked first (TD-5420, :func:`_gate`), and nothing is
    returned from one whose chain is broken; each record carries the
    check's ``integrity`` line. The rows are then read from the store
    (its kept writes included), every kept file of the folder and, when
    the store is in memory, ``folder``'s audit.db read-only, as the usage
    report reads them (review rounds 5 and 10), so the export adds up to
    the report; ``sqlite3.Error`` if one cannot be read. ``folder`` names
    the data folder of a store held in memory; ``in_memory`` says this run
    records in memory (a newer version's or an unwritable folder).
    """
    from .audit_integrity import downgraded

    integrity, checked = _gate(store, folder, in_memory)
    found = [
        (ts, name, rowid, row)
        for name, rows in read_each(store, _calls, folder)
        for ts, rowid, row in rows
    ]
    # By time, then file, then id: a file's ids say nothing about another's.
    found.sort(key=lambda f: f[:3])
    out: list[dict[str, object]] = []
    for ts, name, _, row in found:
        record = dict(zip(_EXPORT_COLUMNS, row[:-1], strict=True))
        record["ts"] = datetime.fromtimestamp(ts, tz=UTC).isoformat()
        record["source"] = name
        # A kept file is not checked: its records never read "verified".
        record["integrity"] = integrity if name == checked else downgraded(integrity, [name])
        out.append(record)
    return out


def write_jsonl(rows: list[dict[str, object]], path: Path) -> int:
    """Write one JSON object per record. Returns rows written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for record in rows:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return len(rows)


def write_csv(rows: list[dict[str, object]], path: Path) -> int:
    """Write a header row plus one line per record. Returns data rows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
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
