"""Spend read from every audit database of the folder (TD-5420, review round 4).

A set-aside (``audit.db.tampered-*``, ``audit.db.damaged-*`` or, TD-5421,
``audit.db.newer-*``) starts a
new audit.db, and the rows before it stay only in the kept file; a run
whose log is in memory leaves them in the file on disk. Read from the new
file alone, a $30 chat read $0, so its spend cap reopened, and so did
today's totals and the usage report. So spend is read from the store's own
connection, plus audit.db read-only when that store records in memory,
plus every kept file of the folder read-only (nothing is migrated,
written, checkpointed or created: :func:`tstd.audit_conn.open_read_only`),
summed by chat. A file is read once,
by identity, however many names lead to it. Write ops a lock kept from
landing are written first if they can be, and the rest are read from memory
(review round 7), so their spend is never read as $0.

A file that cannot be read makes the read raise :class:`SpendUnreadable`,
naming every such file: that spend is unknown, never $0, and the chat
pauses and says which files and what to do (JOURNEY1-14, review round 5).
A kept file cannot say which chats it holds, so one that cannot be read
makes every chat's spend unknown until it is moved out of the data folder;
Doctor's audit row names it too (:func:`unreadable_files`).
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

from .audit_conn import is_memory, is_regular, open_read_only, said
from .audit_rows_check import absent_late
from .audit_schema import TURN_KEY
from .audit_tamper import file_identity, kept_files
from .logging import get_logger

log = get_logger("tstd.audit_spend")

if TYPE_CHECKING:
    from .audit_guard import GuardedStore
    from .cost import PriorSpend

_T = TypeVar("_T")
#: A number a reader can sum and convert: not text, not a BLOB, not infinite.
#: BETWEEN, not abs(): abs() of the smallest integer overflows (round 17).
_NUMBER = "typeof({col}) NOT IN ('integer', 'real') OR NOT ({col} BETWEEN -1e300 AND 1e300)"
Source = tuple[str, sqlite3.Connection]
#: The source name of the rows a run whose log is in memory recorded itself.
IN_MEMORY_SOURCE = "this run (in memory)"
#: The source name of the writes a lock kept in memory, not yet in a file.
KEPT_SOURCE = "kept audit writes"
#: A file of the data folder that could not be read, and what SQLite said.
Failure = tuple[str, str]


class SpendUnreadable(sqlite3.DatabaseError):
    """Spend is unknown: ``names`` are the files of the data folder that could not be read."""

    def __init__(self, failures: list[Failure]) -> None:
        self.failures = tuple(failures)
        self.names = tuple(dict.fromkeys(name for name, _ in failures))
        said = "; ".join(f"{name}: {error}" for name, error in failures)
        super().__init__(
            f"{', '.join(self.names)} in the data folder could not be read, "
            f"so spend is unknown: {said}"
        )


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
    # A directory or FIFO at the path holds no spend, and opening a FIFO blocks.
    if (store is None or is_memory(store._live)) and is_regular(live):
        paths.append(live)
    return [*paths, *kept_files(folder)]


@contextlib.contextmanager
def sources(
    store: GuardedStore | None,
    folder: Path | None,
    failures: list[Failure],
    every_table: bool = False,
) -> Iterator[list[Source]]:
    """Every database to read spend from, each once; one that cannot be opened goes in ``failures``.

    ``folder`` is the data folder for a store held only in memory (whose
    own path names none). ``store`` None reads the folder's files alone.
    ``every_table``: the kept writes hold every table, not only model calls
    (the Audit view, TD-5421).
    """
    found: list[Source] = []
    seen: set[tuple[int, int]] = set()
    opened: list[sqlite3.Connection] = []
    if store is not None:
        # Kept writes land first if they can now (review round 7); the rest
        # are read from memory, so their spend is never read as $0.
        store._land_kept()
        # Follow a file another opener set aside, so it is not read twice.
        store._ensure_structure()
        # In memory, audit.db names the file on disk, read beside it (round 10).
        own = IN_MEMORY_SOURCE if is_memory(store._live) else "audit.db"
        found.append((own, store._conn))
        if store._identity is not None and not is_memory(store._live):
            seen.add(store._identity)
        kept = store._kept_rows() if every_table else store._kept_spend()
        if kept is not None:
            opened.append(kept)
            found.append((KEPT_SOURCE, kept))
    try:
        for path in _on_disk(store, folder):
            identity = file_identity(path)
            if identity is None or identity in seen:
                continue
            seen.add(identity)
            try:
                conn = open_read_only(path)
            except sqlite3.Error as exc:
                failures.append((path.name, said(exc)))
                continue
            opened.append(conn)
            try:
                if _has_tables(conn):
                    # Not chain-checked: a value no reader can use makes it
                    # unreadable to all of them (review rounds 15 and 16).
                    check_values(conn)
                    found.append((path.name, conn))
            except sqlite3.Error as exc:
                failures.append((path.name, said(exc)))
            except ValueError as exc:
                failures.append((path.name, f"a value of the wrong kind: {said(exc)}"))
        yield found
    finally:
        for conn in opened:
            conn.close()


#: Each model_calls column and the SQL that says a value in it is one no
#: reader can use: text that is not text, a number that is not a finite number,
#: a time datetime cannot show (review rounds 15 and 16). Not a policy on
#: values: a fractional or negative count a provider sent is readable, and the
#: log records what it was given. Every column must be there (round 18).
_UNUSABLE = {
    "session_id": "typeof(session_id) != 'text'",
    "turn_id": "typeof(turn_id) NOT IN ('integer', 'null')",
    "tier": "typeof(tier) != 'text'",
    "model": "typeof(model) != 'text'",
    "prompt_tokens": _NUMBER.format(col="prompt_tokens"),
    "cached_prompt_tokens": _NUMBER.format(col="cached_prompt_tokens"),
    "completion_tokens": _NUMBER.format(col="completion_tokens"),
    "cost": _NUMBER.format(col="cost"),
    "is_classifier": _NUMBER.format(col="is_classifier"),
    # 0 to the year 9999: a time datetime can show.
    "ts": "typeof(ts) NOT IN ('real', 'integer') OR NOT (ts BETWEEN 0 AND 253402300799)",
}
_TEXT = ("session_id", "tier", "model")


def check_values(conn: sqlite3.Connection) -> None:
    """Raise when a model call in this file holds a value no reader can use.

    For the files that are not chain-checked: kept files, and audit.db read
    from disk when a run records in memory. One edited by hand (a BLOB for a
    model, a count of 9e999, a time of 'x', text that is not UTF-8) is then
    unreadable to every reader alike, and to Doctor (review rounds 15, 16).
    ValueError for a value of the wrong kind; sqlite3.Error for text that
    is not UTF-8 (reading the distinct texts decodes them).
    """
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'model_calls'"
    ).fetchone():
        return
    have = {row[1] for row in conn.execute("PRAGMA table_info(model_calls)")}
    # Every column has been there since the first schema: one missing or
    # renamed is an edit some reader would fail on, so all fail (round 18).
    missing = sorted(set(_UNUSABLE) - have)
    if missing:
        raise sqlite3.OperationalError(f"no such column in model_calls: {', '.join(missing)}")
    tests = " OR ".join(f"({sql})" for sql in _UNUSABLE.values())
    if conn.execute(f"SELECT 1 FROM model_calls WHERE {tests} LIMIT 1").fetchone() is not None:
        raise ValueError("a model call holds a value of the wrong kind")
    for col in _TEXT:
        conn.execute(f"SELECT DISTINCT {col} FROM model_calls").fetchall()
    # The export orders by rowid: a table rebuilt WITHOUT ROWID has none (round 19).
    conn.execute("SELECT rowid FROM model_calls LIMIT 1").fetchall()
    # The sums readers take, over the whole file: one past an integer
    # raises here, for every reader alike, not in one reader's query.
    conn.execute(
        "SELECT SUM(prompt_tokens), SUM(cached_prompt_tokens), SUM(completion_tokens),"
        " SUM(prompt_tokens + completion_tokens), SUM(cost) FROM model_calls"
    ).fetchone()


def _has_tables(conn: sqlite3.Connection) -> bool:
    # A database with no tables at all (a new, empty file) holds no spend.
    return bool(conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0])


def _fetch(conn: sqlite3.Connection, sql: str) -> list[Any]:
    return conn.execute(sql).fetchall()


def _totals_rows(
    conn: sqlite3.Connection, sql: str
) -> list[tuple[str, str, int, int, int, float, float, str]]:
    """One file's usage rows, converted here so a bad value names this file (round 14)."""
    return [
        (
            str(key),
            str(tier),
            int(prompt or 0),
            int(cached or 0),
            int(completion or 0),
            float(cost or 0.0),
            float(classifier or 0.0),
            str(day),
        )
        for key, tier, prompt, cached, completion, cost, classifier, day in _fetch(conn, sql)
    ]


def read_each(
    store: GuardedStore | None,
    read: Callable[[sqlite3.Connection], _T],
    folder: Path | None = None,
) -> list[tuple[str, _T]]:
    """``read`` run on every database of the folder, by name.

    Every file is tried; raises :class:`SpendUnreadable` naming each one
    that could not be opened or read.
    """
    failures: list[Failure] = []
    results: list[tuple[str, _T]] = []
    with sources(store, folder, failures) as found:
        for name, conn in found:
            try:
                results.append((name, read(conn)))
            except sqlite3.Error as exc:
                failures.append((name, said(exc)))
            except (TypeError, ValueError, OverflowError) as exc:
                # A kept file is not checked: a value of the wrong kind in it
                # (a BLOB for a model, a token count past any integer) makes it
                # unreadable, never a crash (review rounds 13 and 14). Reads
                # convert their values inside ``read`` so this sees them.
                failures.append((name, f"a value of the wrong kind: {said(exc)}"))
    if failures:
        # Soften unreadable kept/audit files to a warning so a corrupt or moved
        # audit file never pauses chats or breaks Usage Export; Doctor still
        # reports them via unreadable_files().
        log.warning(
            "skipping unreadable audit file(s) while reading spend",
            extra={
                "extra_fields": {
                    "files": [name for name, _ in failures],
                    "errors": [err for _, err in failures],
                }
            },
        )
    return results


def unreadable_files(folder: Path, live_too: bool = False) -> list[Failure]:
    """The kept files (and audit.db, with ``live_too``) whose spend cannot be read.

    For Doctor (review round 5): each one makes every chat's spend unknown.
    """
    paths = [*([folder / "audit.db"] if live_too else []), *kept_files(folder)]
    failures: list[Failure] = []
    for path in paths:
        if not is_regular(path):
            continue
        try:
            conn = open_read_only(path)
        except sqlite3.Error as exc:
            failures.append((path.name, said(exc)))
            continue
        try:
            if _has_tables(conn):
                conn.execute(f"SELECT COUNT(*) FROM {COSTS}").fetchone()
                check_values(conn)  # as every reader does (review round 15)
        except sqlite3.Error as exc:
            failures.append((path.name, said(exc)))
        except ValueError as exc:
            failures.append((path.name, f"a value of the wrong kind: {said(exc)}"))
        finally:
            conn.close()
    return failures


def session_spend(
    store: GuardedStore | None, session_id: str, folder: Path | None = None
) -> PriorSpend:
    """Everything *session_id* has spent, from every database of the folder (JOURNEY1-14)."""
    from .cost import PriorSpend

    parts = [part for _, part in read_each(store, partial(_spend, session_id=session_id), folder)]
    by_tier: dict[str, float] = {}
    zero: dict[str, int] = {}
    for part in parts:
        for tier, cost in part.by_tier.items():
            by_tier[tier] = by_tier.get(tier, 0.0) + cost
        for model, count in part.zero_cost_by_model.items():
            zero[model] = zero.get(model, 0) + count
    return PriorSpend(
        by_tier=by_tier,
        tokens=sum(p.tokens for p in parts),
        today_cost=sum(p.today_cost for p in parts),
        today_tokens=sum(p.today_tokens for p in parts),
        classifier_cost=sum(p.classifier_cost for p in parts),
        zero_cost_by_model=zero,
    )


def cut_turn_spend(
    store: GuardedStore | None, session_id: str, folder: Path | None = None, since: float = 0.0
) -> tuple[float, int]:
    """What a turn a restart cut off had already spent: (dollars, tokens) (TD-5458).

    A turn's row is written when it completes, its calls as each finishes
    (TD-5525); a turn the daemon died in leaves calls with no turn row, after
    the session's last one. Their sum is what the sealing ``turn_complete``
    reports, not 0. A summary written before the turn began, *since*, is no
    part of it (TD-5512).
    """
    read = partial(_cut, session_id=session_id, since=since)
    parts = [part for _, part in read_each(store, read, folder)]
    # A finished turn's calls are its own, whatever a clock set back says of
    # their times, and whichever file its row is in: a log set aside during a
    # turn holds the turn's first calls, the next one its row.
    finished = {key for part in parts for key in part.finished}
    left = [call for part in parts for call in part.calls if call.turn not in finished]
    return round(sum(c.cost for c in left), 6), sum(c.tokens for c in left)


class _Calls(NamedTuple):
    """What one turn's calls came to; ``turn`` is None for a call that names none."""

    turn: str | None
    cost: float
    tokens: int


class _Cut(NamedTuple):
    calls: list[_Calls]
    finished: list[str]


def _cut(conn: sqlite3.Connection, session_id: str, since: float) -> _Cut:
    # A file from before v12 says which calls are a finished turn's in turn_id alone.
    keyed = TURN_KEY not in absent_late(conn, "model_calls")
    turn = "turn_key" if keyed else "NULL"
    rows = conn.execute(
        f"SELECT {turn}, SUM(cost), SUM(prompt_tokens + completion_tokens)"
        " FROM model_calls WHERE session_id = ? AND turn_id IS NULL AND is_classifier = 0"
        " AND ts > COALESCE((SELECT MAX(ts) FROM turns WHERE session_id = ?), 0) AND ts >= ?"
        " GROUP BY 1",
        (session_id, session_id, since),
    ).fetchall()
    calls = [
        _Calls(None if key is None else str(key), float(cost or 0.0), int(tokens or 0))
        for key, cost, tokens in rows
    ]
    if not keyed:
        return _Cut(calls, [])
    done = conn.execute(
        "SELECT turn_key FROM turns WHERE session_id = ? AND turn_key IS NOT NULL", (session_id,)
    ).fetchall()
    return _Cut(calls, [str(key) for (key,) in done])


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
    # TD-5458: calls that used tokens and cost nothing. Whether that was
    # free or unknown is the catalog's call, made by the tracker.
    zero = {
        str(model): int(count)
        for model, count in conn.execute(
            "SELECT model, COUNT(*) FROM model_calls WHERE session_id = ? AND is_classifier = 0"
            " AND cost = 0 AND prompt_tokens + completion_tokens > 0 GROUP BY model",
            (session_id,),
        ).fetchall()
    }
    return PriorSpend(
        by_tier=by_tier,
        tokens=tokens,
        today_cost=today,
        today_tokens=today_tokens,
        classifier_cost=classifier,
        zero_cost_by_model=zero,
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
    for _name, rows in read_each(store, partial(_totals_rows, sql=sql), folder):
        for key, tier, prompt, cached, completion, cost, classifier, day in rows:
            k = (key, tier)
            p0, c0, o0, cost0, cls0, day0 = totals.get(k, (0, 0, 0, 0.0, 0.0, ""))
            totals[k] = (
                p0 + prompt,
                c0 + cached,
                o0 + completion,
                cost0 + cost,
                cls0 + classifier,
                max(day0, day),
            )
    return totals
