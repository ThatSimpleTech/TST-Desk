"""The undo store's index of one folder: what lay where at each point (TD-5585).

``now`` holds every file as the last look found it. ``log`` holds what each
look found changed, with the state before and after. So a file at a point is
the ``before`` of its first change after that point, or how it is now.

One transaction per look: killed in the middle, the index says what it said
before, and the next look finds the same changes again.

Numbers of points begin at the second the index was made in, so that a number
kept elsewhere never names another point after the store was emptied.
"""

from __future__ import annotations

import os
import time
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from .sqlite_close import close_by
from .undo_pack import connect, writing

#: Raised with each change an older app could not read.
VERSION = 1

_SCHEMA = """
create table if not exists meta(k text primary key, v text) without rowid;
create table if not exists now(
  path blob primary key, stamp text not null, mode int not null, obj blob not null
) without rowid;
create table if not exists points(
  id integer primary key autoincrement, session text not null, seq int not null,
  kind text not null, call_id text not null, at real not null
);
create index if not exists points_session on points(session, seq);
create table if not exists log(
  point int not null, path blob not null, before blob, bmode int, after blob, amode int,
  who int not null
);
create index if not exists log_point on log(point);
create index if not exists log_path on log(path, point);
create table if not exists who(id integer primary key, booked text not null unique);
create table if not exists calls(
  session text not null, call_id text not null, paths blob, running int not null,
  primary key(session, call_id)
) without rowid;
create table if not exists putting_back(
  path blob primary key, obj blob, mode int, session text not null
) without rowid;
create table if not exists left_out(path blob primary key, why text not null) without rowid;
create table if not exists left_gone(
  path blob primary key, why text not null, point int not null
) without rowid;
"""


class State(NamedTuple):
    """One path at one moment: what stands for its content, and its rights."""

    obj: bytes
    mode: int


class Known(NamedTuple):
    stamp: str
    mode: int
    obj: bytes


class Row(NamedTuple):
    """One change of one path, as a look found it."""

    point: int
    path: bytes
    before: State | None
    after: State | None
    booked: str


class NewerIndex(Exception):
    """A newer app wrote this index; this one leaves it alone."""


def _state(obj: bytes | None, mode: int | None) -> State | None:
    return None if obj is None else State(obj, mode or 0)


class Index:
    """The database of one folder. The caller holds the folder's lock around every method."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.db = connect(path)
        try:
            version = self.db.execute("pragma user_version").fetchone()[0]
            if version > VERSION:
                raise NewerIndex(path.name)
            if version < VERSION:
                self.db.executescript(_SCHEMA)
                with writing(self.db):
                    if self.db.execute("select 1 from sqlite_sequence").fetchone() is None:
                        self.db.execute(
                            "insert into sqlite_sequence values('points', ?)", (int(time.time()),)
                        )
                    self.db.execute(f"pragma user_version={VERSION}")
        except BaseException:
            self.db.close()
            raise

    @contextmanager
    def writing(self) -> Iterator[None]:
        with writing(self.db):
            yield

    def get(self, key: str) -> str | None:
        row = self.db.execute("select v from meta where k=?", (key,)).fetchone()
        return row[0] if row else None

    def note(self, key: str, value: str) -> None:
        self.db.execute("insert or replace into meta values(?,?)", (key, value))

    # ── What lies there now ──────────────────────────────────────────────

    def now(self) -> dict[bytes, Known]:
        """Every path as the last look found it. Read for each look and let go
        again: held in memory, 50,000 files would take the engine 20 MB.
        """
        rows = self.db.execute("select path, stamp, mode, obj from now")
        return {path: Known(stamp, mode, obj) for path, stamp, mode, obj in rows}

    def now_at(self, path: bytes) -> Known | None:
        row = self.db.execute("select stamp, mode, obj from now where path=?", (path,)).fetchone()
        return Known(*row) if row else None

    def below(self, folder: bytes) -> list[bytes]:
        """The paths in *folder*, at any depth, as the last look found them."""
        rows = self.db.execute(
            "select path from now where path > ? and path < ?", (folder + b"/", folder + b"0")
        )
        return [path for (path,) in rows]

    def enter(
        self,
        took: Iterable[tuple[bytes, Known]],
        gone: Iterable[bytes],
        left: Mapping[bytes, str] | None,
        changes: Sequence[Row],
    ) -> None:
        """What a look found. *left* is None when it didn't look at everything."""
        self._add_changes(changes)
        self.db.executemany(
            "insert or replace into now values(?,?,?,?)", ((path, *known) for path, known in took)
        )
        self.db.executemany("delete from now where path=?", ((p,) for p in gone))
        if left is not None:
            self.db.execute("delete from left_out")
            self.db.executemany("insert into left_out values(?,?)", left.items())
            self.db.execute("delete from left_gone where path in (select path from left_out)")

    def enter_lost(self, point: int, lost: Mapping[bytes, str]) -> None:
        """What the last look had left out, and this one found gone: none of it can come back."""
        self.db.executemany(
            "insert or replace into left_gone values(?,?,?)",
            ((path, why, point) for path, why in lost.items()),
        )

    def lost(self, since: int | None) -> dict[bytes, str]:
        return dict(
            self.db.execute("select path, why from left_gone where point > ?", (since or 0,))
        )

    # ── Points and changes ───────────────────────────────────────────────

    def add_point(self, session: str, seq: int, kind: str, call_id: str) -> int:
        made = self.db.execute(
            "insert into points(session, seq, kind, call_id, at) values(?,?,?,?,?)",
            (session, seq, kind, call_id, time.time()),
        )
        assert made.lastrowid is not None
        return made.lastrowid

    def session_of(self, point: int) -> str | None:
        """The chat a point belongs to; None when there is no such point (any more)."""
        row = self.db.execute("select session from points where id=?", (point,)).fetchone()
        return row[0] if row else None

    def time_of(self, point: int) -> float | None:
        row = self.db.execute("select at from points where id=?", (point,)).fetchone()
        return row[0] if row else None

    def first_point(self, session: str, seq: int) -> int | None:
        row = self.db.execute(
            "select min(id) from points where session=? and seq>=?", (session, seq)
        ).fetchone()
        return row[0] if row else None

    def turn_point(self, session: str, seq: int) -> int | None:
        """The point of one message of the person's."""
        row = self.db.execute(
            "select min(id) from points where session=? and seq=? and kind='turn'", (session, seq)
        ).fetchone()
        return row[0] if row else None

    def before_calls(self, session: str, calls: Collection[str]) -> int | None:
        """The first point before one of a chat's *calls*, or before what a helper did for one.

        A call's name in the store begins with the call that the chat knows.
        """
        rows = self.db.execute(
            "select id, call_id from points where session=? and kind='before' order by id",
            (session,),
        )
        return next((point for point, call in rows if call.partition(" ")[0] in calls), None)

    def last_stop(self, before: int) -> int:
        """The last point before that one that a person may go back to: a message, or an undo."""
        row = self.db.execute(
            "select max(id) from points where id < ? and kind in ('turn', 'put_back')", (before,)
        ).fetchone()
        return row[0] or 0

    def put_backs(self) -> set[int]:
        """The points at which a putting back had just ended."""
        rows = self.db.execute("select id from points where kind='put_back_done'")
        return {point for (point,) in rows}

    def put_back_from(self, point: int) -> int | None:
        """The point at which the putting back that began at *point* had ended, if one did."""
        row = self.db.execute(
            "select d.id, d.kind from points b join points d on d.id > b.id "
            "and d.session = b.session and d.kind in ('put_back', 'put_back_done') "
            "where b.id = ? and b.kind = 'put_back' order by d.id limit 1",
            (point,),
        ).fetchone()
        return int(row[0]) if row is not None and row[1] == "put_back_done" else None

    def has_points(self) -> bool:
        return self.db.execute("select 1 from points limit 1").fetchone() is not None

    def last_point(self) -> int:
        return self.db.execute("select max(id) from points").fetchone()[0] or 0

    def last_turn(self, session: str) -> int:
        """The point of the chat's last message, or its first point of all."""
        row = self.db.execute(
            "select coalesce(max(case when kind='turn' then id end), min(id)) "
            "from points where session=?",
            (session,),
        ).fetchone()
        return row[0] or 0

    def _who(self, booked: str) -> int:
        self.db.execute("insert or ignore into who(booked) values(?)", (booked,))
        found = self.db.execute("select id from who where booked=?", (booked,)).fetchone()
        return int(found[0])

    def _add_changes(self, rows: Sequence[Row]) -> None:
        ids = {booked: self._who(booked) for booked in {row.booked for row in rows}}
        self.db.executemany(
            "insert into log values(?,?,?,?,?,?,?)",
            (
                (
                    row.point,
                    row.path,
                    row.before.obj if row.before else None,
                    row.before.mode if row.before else None,
                    row.after.obj if row.after else None,
                    row.after.mode if row.after else None,
                    ids[row.booked],
                )
                for row in rows
            ),
        )

    def changes(self, after: int, until: int | None = None, path: bytes | None = None) -> list[Row]:
        """What changed after point *after* up to and with *until*, oldest first."""
        where, args = "log.point > ?", [after]
        if until is not None:
            where, args = where + " and log.point <= ?", [*args, until]
        sql = (
            "select point, path, before, bmode, after, amode, booked from log "
            f"join who on who.id = log.who where {where}"
        )
        found = (
            self.db.execute(f"{sql} order by log.rowid", args)
            if path is None
            else self.db.execute(f"{sql} and path=? order by log.rowid", [*args, path])
        )
        return [
            Row(point, name, _state(before, bmode), _state(then, amode), booked)
            for point, name, before, bmode, then, amode, booked in found
        ]

    def at(self, point: int, path: bytes) -> State | None:
        """How *path* was at *point*; None when nothing was there."""
        row = self.db.execute(
            "select before, bmode from log where path=? and point>? order by point, rowid limit 1",
            (path, point),
        ).fetchone()
        if row is not None:
            return _state(*row)
        known = self.now_at(path)
        return State(known.obj, known.mode) if known else None

    def last_mode(self, point: int, path: bytes) -> int | None:
        """The rights *path* had at *point*; else what it has now, or had last."""
        state = self.at(point, path) or self.now_at(path)
        if state is not None:
            return state.mode
        row = self.db.execute(
            "select bmode from log where path=? and before is not null order by rowid desc limit 1",
            (path,),
        ).fetchone()
        return row[0] if row else None

    def before(self, point: int, path: bytes) -> State | None:
        """How *path* was just before the look of *point*."""
        return self.at(point - 1, path)

    def rebook(self, after: int, path: bytes, obj: bytes, booked: str) -> None:
        """Say anew who gave *path* the content *obj* since point *after*."""
        where = "path=? and after=? and point>?"
        if self.db.execute(f"select 1 from log where {where}", (path, obj, after)).fetchone():
            self.db.execute(
                f"update log set who=? where {where}", (self._who(booked), path, obj, after)
            )

    def only_between(self, path: bytes, obj: bytes, stop: int) -> bool:
        """Whether *obj* came to *path* after point *stop*, and nothing else names it."""
        if self.db.execute("select 1 from now where obj=?", (obj,)).fetchone():
            return False
        rows = self.db.execute(
            "select path, after=?1, point from log where before=?1 or after=?1", (obj,)
        ).fetchall()
        return any(came for _, came, _ in rows) and all(
            where == path and point > stop for where, _, point in rows
        )

    def not_kept(self, path: bytes, obj: bytes, instead: bytes) -> None:
        """The content *obj* of *path* goes; *instead* stands where it stood."""
        for side in ("before", "after"):
            self.db.execute(
                f"update log set {side}=? where path=? and {side}=?", (instead, path, obj)
            )

    def by_hand_since(self, point: int, hand: str) -> set[bytes]:
        rows = self.db.execute(
            "select distinct path from log join who on who.id = log.who "
            "where log.point > ? and booked = ?",
            (point, hand),
        )
        return {p for (p,) in rows}

    def typed_before(self, point: int, path: bytes, session: str, hand: str) -> bool:
        """Whether *hand* changed *path* between the chat's last message before *point* and it."""
        turn = self.db.execute(
            "select max(id) from points where session=? and kind='turn' and id<=?",
            (session, point),
        ).fetchone()[0]
        row = self.db.execute(
            "select 1 from log join who on who.id = log.who "
            "where path=? and log.point > ? and log.point < ? and booked=? limit 1",
            (path, turn or 0, point, hand),
        )
        return row.fetchone() is not None

    # ── Calls that are open, and a putting back that is under way ────────

    def open_call(self, session: str, call_id: str, paths: frozenset[bytes] | None) -> None:
        packed = None if paths is None else b"\0".join(sorted(paths))
        self.db.execute("insert or replace into calls values(?,?,?,0)", (session, call_id, packed))

    def running_call(self, session: str, call_id: str) -> None:
        self.db.execute(
            "update calls set running=1 where session=? and call_id=?", (session, call_id)
        )

    def close_call(self, session: str, call_id: str) -> None:
        self.db.execute("delete from calls where session=? and call_id=?", (session, call_id))

    def open_calls(self) -> list[tuple[str, str, frozenset[bytes] | None, bool]]:
        rows = self.db.execute("select session, call_id, paths, running from calls")
        return [
            (s, c, None if p is None else frozenset(filter(None, p.split(b"\0"))), bool(running))
            for s, c, p, running in rows
        ]

    def put_back_begins(self, session: str, wanted: Iterable[tuple[bytes, State | None]]) -> None:
        # "/" is no path: it says that one goes on, though it may be for folders only.
        self.db.executemany(
            "insert or replace into putting_back values(?,?,?,?)",
            (
                (p, s.obj if s else None, s.mode if s else None, session)
                for p, s in [(b"/", None), *wanted]
            ),
        )

    def putting_back(self) -> dict[bytes, tuple[State | None, str]]:
        rows = self.db.execute("select path, obj, mode, session from putting_back")
        return {path: (_state(obj, mode), session) for path, obj, mode, session in rows}

    def put_back_ended(self) -> None:
        self.db.execute("delete from putting_back")

    def left_out(self) -> dict[bytes, str]:
        return dict(self.db.execute("select path, why from left_out"))

    # ── Forgetting ───────────────────────────────────────────────────────

    def forget_before(self, moment: float) -> int:
        """Forget the points made before *moment*, and what only they need. How many went."""
        with writing(self.db):
            gone = self.db.execute("delete from points where at < ?", (moment,)).rowcount
            first = self.db.execute("select min(id) from points").fetchone()[0]
            if first is not None:
                self.db.execute("delete from log where point <= ?", (first,))
                self.db.execute("delete from left_gone where point <= ?", (first,))
                self.db.execute("delete from who where id not in (select who from log)")
        if first is None and gone:  # nothing is left to go back to: the files needn't be kept
            self.forget_all()
        return int(gone)

    def first_at(self) -> float | None:
        """When the oldest point was made."""
        at: float | None = self.db.execute("select min(at) from points").fetchone()[0]
        return at

    def forget_all(self) -> None:
        with writing(self.db):
            for table in ("points", "log", "who", "now", "left_out", "left_gone", "putting_back"):
                self.db.execute(f"delete from {table}")
            self.db.execute("delete from meta where k in ('looked', 'slow')")

    def shrink(self) -> None:
        """Give the room of what was forgotten back to the disk."""
        self.db.execute("vacuum")
        self.db.execute("pragma wal_checkpoint(truncate)")

    def objects(self) -> set[bytes]:
        """Everything that ``now`` or a change still names."""
        rows = self.db.execute(
            "select obj from now union select before from log union select after from log"
        )
        return {obj for (obj,) in rows if obj is not None}

    def names(self, obj: bytes) -> bool:
        """Whether ``now`` or a change names this content."""
        sql = (
            "select 1 from now where obj=?1 union all select 1 from log where before=?1 or after=?1"
        )
        return self.db.execute(sql, (obj,)).fetchone() is not None

    def held(self) -> int:
        """Bytes the index itself takes on the disk."""
        total = 0
        for suffix in ("", "-wal", "-shm"):
            try:
                total += os.stat(f"{self.path}{suffix}").st_size
            except OSError:
                continue
        return total

    def close(self, *, until: float | None = None) -> None:
        if until is not None:
            close_by(self.db, self.path, until)
        self.db.close()


__all__ = ["VERSION", "Index", "Known", "NewerIndex", "Row", "State"]
