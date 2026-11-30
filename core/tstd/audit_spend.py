"""Spend read from every audit database of the folder (TD-5420, review round 4).

A set-aside (``audit.db.tampered-*`` or ``audit.db.damaged-*``) starts a
new audit.db, and the rows before it stay only in the kept file; a run
whose log is in memory leaves them in the file on disk. Read from the new
file alone, a $30 chat read $0, so its spend cap reopened, and so did
today's totals and the usage report. So spend is read from the store's own
connection, plus audit.db read-only when that store records in memory,
plus every kept file of the folder read-only (nothing is migrated,
written, checkpointed or created: :func:`tstd.audit_conn.open_read_only`),
summed by chat. A file is read once,
by identity, however many names lead to it.

A file that cannot be read makes the read raise ``sqlite3.Error`` naming
it: that spend is unknown, never $0, and the chat pauses and says so
(JOURNEY1-14). A kept file cannot say which chats it holds, so one that
cannot be read makes every chat's spend unknown until it is moved out of
the data folder.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from .audit_conn import is_memory, open_read_only
from .audit_tamper import file_identity, kept_files

if TYPE_CHECKING:
    from .audit_guard import GuardedStore
    from .cost import PriorSpend

_T = TypeVar("_T")
Source = tuple[str, sqlite3.Connection]

#: The body of the ``costs`` view, read from ``model_calls`` itself so a kept
#: file's own (possibly changed) view is not believed; a test compares them.
COSTS = (
    "(SELECT session_id, turn_id, tier,"
    " date(datetime(ts, 'unixepoch', 'localtime')) AS day,"
    " SUM(prompt_tokens) AS prompt_tokens,"
    " SUM(cached_prompt_tokens) AS cached_prompt_tokens,"
    " SUM(completion_tokens) AS completion_tokens,"
    " SUM(CASE WHEN is_classifier = 0 THEN cost ELSE 0 END) AS cost,"
    " SUM(CASE WHEN is_classifier = 1 THEN cost ELSE 0 END) AS classifier_cost"
    " FROM model_calls GROUP BY session_id, turn_id, tier, day)"
)


def _on_disk(store: GuardedStore | None, folder: Path | None) -> list[Path]:
    """The files besides the store's own connection that hold this folder's spend."""
    if store is not None and not is_memory(store._db_path):
        folder = store._db_path.parent
    if folder is None:
        return []
    paths: list[Path] = []
    live = folder / "audit.db"
    if (store is None or is_memory(store._live)) and live.exists():
        paths.append(live)
    return [*paths, *kept_files(folder)]


@contextlib.contextmanager
def sources(store: GuardedStore | None, folder: Path | None = None) -> Iterator[list[Source]]:
    """Every database to read spend from, each once; raises naming one that cannot be opened.

    ``folder`` is the data folder for a store held only in memory (whose
    own path names none). ``store`` None reads the folder's files alone.
    """
    found: list[Source] = []
    seen: set[tuple[int, int]] = set()
    if store is not None:
        # Follow a file another opener set aside, so it is not read twice.
        store._ensure_structure()
        found.append(("audit.db", store._conn))
        if store._identity is not None and not is_memory(store._live):
            seen.add(store._identity)
    opened: list[sqlite3.Connection] = []
    try:
        for path in _on_disk(store, folder):
            identity = file_identity(path)
            if identity is None or identity in seen:
                continue
            seen.add(identity)
            conn = _read(path.name, partial(open_read_only, path))
            opened.append(conn)
            if _read(path.name, partial(_has_tables, conn)):
                found.append((path.name, conn))
        yield found
    finally:
        for conn in opened:
            conn.close()


def _has_tables(conn: sqlite3.Connection) -> bool:
    # A database with no tables at all (a new, empty file) holds no spend.
    return bool(conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0])


def _fetch(conn: sqlite3.Connection, sql: str) -> list[Any]:
    return conn.execute(sql).fetchall()


def _read(name: str, read: Callable[[], _T]) -> _T:
    try:
        return read()
    except sqlite3.Error as exc:
        raise sqlite3.DatabaseError(
            f"{name} in the data folder could not be read, so spend is unknown: {exc}"
        ) from exc


def session_spend(
    store: GuardedStore | None, session_id: str, folder: Path | None = None
) -> PriorSpend:
    """Everything *session_id* has spent, from every database of the folder (JOURNEY1-14)."""
    from .cost import PriorSpend

    parts: list[PriorSpend] = []
    with sources(store, folder) as found:
        for name, conn in found:
            parts.append(_read(name, partial(_spend, conn, session_id)))
    by_tier: dict[str, float] = {}
    for part in parts:
        for tier, cost in part.by_tier.items():
            by_tier[tier] = by_tier.get(tier, 0.0) + cost
    return PriorSpend(
        by_tier=by_tier,
        tokens=sum(p.tokens for p in parts),
        today_cost=sum(p.today_cost for p in parts),
        today_tokens=sum(p.today_tokens for p in parts),
        classifier_cost=sum(p.classifier_cost for p in parts),
    )


def _spend(conn: sqlite3.Connection, session_id: str) -> PriorSpend:
    """One database's share. Classifier calls count apart, as the tracker counts them.

    "Today" is the local day, as the ``costs`` view and the tracker reckon it.
    """
    from .cost import PriorSpend

    rows = conn.execute(
        "SELECT tier, is_classifier, SUM(cost), SUM(prompt_tokens + completion_tokens),"
        " SUM(CASE WHEN date(datetime(ts, 'unixepoch', 'localtime'))"
        " = date('now', 'localtime') THEN cost ELSE 0 END),"
        " SUM(CASE WHEN date(datetime(ts, 'unixepoch', 'localtime'))"
        " = date('now', 'localtime') THEN prompt_tokens + completion_tokens ELSE 0 END)"
        " FROM model_calls WHERE session_id = ? GROUP BY tier, is_classifier",
        (session_id,),
    ).fetchall()
    by_tier: dict[str, float] = {}
    tokens = today_tokens = 0
    today = classifier = 0.0
    for tier, is_classifier, cost, toks, day_cost, day_toks in rows:
        if is_classifier:
            classifier += float(cost or 0.0)
            continue
        by_tier[str(tier)] = by_tier.get(str(tier), 0.0) + float(cost or 0.0)
        tokens += int(toks or 0)
        today += float(day_cost or 0.0)
        today_tokens += int(day_toks or 0)
    return PriorSpend(
        by_tier=by_tier,
        tokens=tokens,
        today_cost=today,
        today_tokens=today_tokens,
        classifier_cost=classifier,
    )


#: Per (bucket key, tier): prompt, cached and completion tokens, cost,
#: classifier cost, and the latest day.
Totals = dict[tuple[str, str], tuple[int, int, int, float, float, str]]


def usage_totals(store: GuardedStore | None, key_expr: str, folder: Path | None = None) -> Totals:
    """Spend per ``key_expr`` bucket per tier, summed over every database of the folder."""
    totals: Totals = {}
    sql = (
        f"SELECT {key_expr}, tier, SUM(prompt_tokens), SUM(cached_prompt_tokens),"
        " SUM(completion_tokens), SUM(cost), SUM(classifier_cost), MAX(day)"
        f" FROM {COSTS} GROUP BY {key_expr}, tier"
    )
    with sources(store, folder) as found:
        for name, conn in found:
            rows = _read(name, partial(_fetch, conn, sql))
            for key, tier, prompt, cached, completion, cost, classifier, day in rows:
                k = (str(key), str(tier))
                p0, c0, o0, cost0, cls0, day0 = totals.get(k, (0, 0, 0, 0.0, 0.0, ""))
                totals[k] = (
                    p0 + int(prompt or 0),
                    c0 + int(cached or 0),
                    o0 + int(completion or 0),
                    cost0 + float(cost or 0.0),
                    cls0 + float(classifier or 0.0),
                    max(day0, str(day)),
                )
    return totals
