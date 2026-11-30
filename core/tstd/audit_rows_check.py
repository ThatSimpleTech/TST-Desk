"""What the Audit view checks in a file before it reads its rows (TD-5421, review round 1).

The view filters in SQL, so a row whose value no reader can use (a text
time, a BLOB session) was dropped by a filter rather than named: a silent
omission, in an audit log. And a table renamed, dropped or replaced by a
view was skipped as if the file were older, while the file was listed as
read. So, before any filter runs, every table the read touches is checked:

- it is there, as a table, unless the file's own ``schema_migrations``
  version predates the step that made it (an older kept file); a column a
  later step added (``LATE_COLUMNS``, TD-5423) likewise;
- no column shadows the real row number (``rowid``, ``_rowid_``, ``oid``,
  a TD-5420 tamper): every page would show one id and repeat rows;
- every value is one the view can show and the filters can match: the
  time a number a calendar holds, the session and every filtered field
  text, no BLOB, no infinite number, and the filtered text decodes.

A file that fails is an error naming it (:class:`tstd.audit_rows.AuditUnreadable`).
"""

from __future__ import annotations

import functools
import sqlite3
from collections.abc import Iterable, Mapping

from .audit_schema import DATA_COLUMNS, LATE_COLUMNS

#: A time datetime can show: 0 to the year 9999.
LAST_TS = 253402300799.0
_SHADOW = frozenset({"rowid", "_rowid_", "oid"})
_TIME = f"typeof(ts) NOT IN ('integer', 'real') OR NOT (ts BETWEEN 0 AND {LAST_TS})"
_BIG = 1.79e308


@functools.cache
def table_since() -> dict[str, int]:
    """The schema version each table first appears at, read from MIGRATIONS themselves."""
    from .audit import MIGRATIONS

    conn = sqlite3.connect(":memory:")
    try:
        since: dict[str, int] = {}
        for version, sql in enumerate(MIGRATIONS, start=1):
            conn.executescript(sql)
            for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
                since.setdefault(str(name), version)
        return since
    finally:
        conn.close()


def file_version(conn: sqlite3.Connection) -> int | None:
    """The file's newest schema step, or None when it has no readable record of one."""
    try:
        row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
    except sqlite3.Error:
        return None
    value = row[0] if row else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def present_tables(conn: sqlite3.Connection, wanted: Iterable[str]) -> set[str]:
    """Which of ``wanted`` this file has; ValueError for one it should have and does not.

    A table is legitimately absent only from a file whose schema version
    predates it. Gone, renamed or replaced by a view in a file that says it
    is new enough, it is an error, never an empty kind.
    """
    tables = {
        str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    version = file_version(conn)
    since = table_since()
    found: set[str] = set()
    for table in wanted:
        if table in tables:
            _check_rowid(conn, table)
            found.add(table)
            continue
        if version is not None and version < since.get(table, 1):
            continue
        said = f"schema version {version}" if version is not None else "no schema version"
        raise ValueError(f"its {table} table is missing or is not a table, though it has {said}")
    return found


@functools.cache
def late_since() -> int:
    """The schema version that added the late columns (TD-5423), read from MIGRATIONS."""
    from .audit import MIGRATIONS

    return next(i for i, sql in enumerate(MIGRATIONS, start=1) if "worker_id" in sql)


def absent_late(conn: sqlite3.Connection, table: str) -> frozenset[str]:
    """``table``'s late columns this file lacks; ValueError when it should have them.

    Only a file whose schema version predates the step lacks them; a newer
    one without them was changed, and is named rather than read short.
    """
    late = LATE_COLUMNS.get(table, ())
    if not late:
        return frozenset()
    have = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}
    absent = frozenset(c for c in late if c not in have)
    version = file_version(conn)
    if absent and (version is None or version >= late_since()):
        said = f"schema version {version}" if version is not None else "no schema version"
        raise ValueError(f"column {min(absent)} of {table} is missing, though it has {said}")
    return absent


def _check_rowid(conn: sqlite3.Connection, table: str) -> None:
    names = [str(r[1]) for r in conn.execute(f"PRAGMA table_xinfo({table})")]
    shadow = sorted(n for n in names if n.lower() in _SHADOW)
    if shadow:
        raise ValueError(f"a column named {shadow[0]} in {table} hides the real row numbers")


def check_values(conn: sqlite3.Connection, table: str, text_columns: Iterable[str]) -> None:
    """Raise when a row of ``table`` holds a value the view cannot show or filter on.

    ``text_columns`` are the columns the filters match as text, besides the
    session. ValueError for a value of the wrong kind; sqlite3.Error for
    text that does not decode, and for a column that is gone.
    """
    have = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}
    absent = absent_late(conn, table)
    columns = tuple(c for c in DATA_COLUMNS[table] if c not in absent)
    missing = sorted(set(columns) - have)
    if missing:
        raise sqlite3.OperationalError(f"no such column in {table}: {', '.join(missing)}")
    texts = tuple(dict.fromkeys(c for c in text_columns if c in columns))
    tests = [f"({sql})" for sql in _unusable(columns, texts).values()]
    found = conn.execute(f"SELECT rowid FROM {table} WHERE {' OR '.join(tests)} LIMIT 1").fetchone()
    if found is not None:
        raise ValueError(f"{table} row {found[0]} holds a value of the wrong kind")
    decoded = [c for c in ("session_id", *texts) if c in columns]
    if decoded:
        # Reading them decodes them: text that is not UTF-8 raises here.
        conn.execute(f"SELECT DISTINCT {', '.join(decoded)} FROM {table}").fetchall()


def _unusable(columns: Iterable[str], texts: Iterable[str]) -> Mapping[str, str]:
    """Each column and the SQL that says one of its values cannot be shown or matched."""
    text_set = set(texts)
    out: dict[str, str] = {}
    for col in columns:
        if col == "ts":
            out[col] = _TIME
        elif col == "session_id":
            out[col] = "typeof(session_id) != 'text'"
        elif col in text_set:
            out[col] = f"typeof({col}) NOT IN ('text', 'null')"
        else:
            out[col] = (
                f"typeof({col}) = 'blob' OR (typeof({col}) = 'real'"
                f" AND ({col} > {_BIG} OR {col} < -{_BIG}))"
            )
    return out
