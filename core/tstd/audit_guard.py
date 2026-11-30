"""The audit store's connection: opened, its structure checked, set aside when changed.

TD-5420, review rounds 3 to 6. :class:`GuardedStore` is the base of
:class:`tstd.audit.AuditStore`. Its structure (:mod:`tstd.audit_structure`)
is checked when it opens, after migrations, and again before a write or a
verification whenever ``PRAGMA schema_version`` moved since the last check
or the file at the path is not the one open, and whenever a write fails.
Each chained insert is also read back by its rowid.

A file that is not the database TST Desk made is set aside
(:mod:`tstd.audit_tamper`): as ``tampered`` when SQLite opens it with a
different structure, as ``damaged`` when SQLite cannot read it (garbage
renamed over it, a malformed page). A write that fails "malformed" is
first tried once more on a reopened connection, since a table rebuilt
behind this connection's back reads that way from its stale schema. A new
database is started at once and the whole pending write goes into it, so
recording never stops and its rows stay consistent with each other. The
whole of it (detect, rename, note, reopen, retry) runs under one
process-wide lock. A folder a newer version wrote is not checked: the
daemon keeps that log in memory (UPGRADE-02).

TD-5421, review round 2: a log whose ``schema_migrations`` names a version
this build does not know, in a folder not marked newer, is set aside as
``newer`` (not ``tampered``: a newer TST Desk may have written it, after a
downgrade and "Continue with a backup") and a new one is started, so
recording to disk never stops. This build cannot check it, so Doctor fails
for it as for any set-aside, without saying it was changed.

If the new database cannot be used either (the old one could not be moved,
or it differs too), this run records in memory, and Doctor says so.

Round 6: the file at the path is the log. A connection whose file is no
longer the one at the path (by device and inode, stat'ed when it was
opened) is closed, never written through or judged; the path is opened
afresh and judged by its own content. A lock anywhere in a write keeps the
whole op for the next one (:mod:`tstd.audit_keep`, round 7).

Round 7: a path that is not a writable regular file (a directory, a FIFO,
a 0400 file) is set aside before SQLite opens it, as ``unusable`` (not a
file: it holds no spend) or as ``tampered``/``damaged``, and a new file is
started; if it cannot be moved, this run records in memory, with a note.

TD-5420, review round 4: before the first write or check, a log the
data-folder key signed is checked with that key and set aside as
``folder-key`` when the key moves to the OS keychain
(:mod:`tstd.audit_folder_store`), under the same lock.
"""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path

from .audit_chain import Chain, ChainReport
from .audit_conn import (
    RUNNING_WAIT_MS,
    cannot_write,
    connect,
    is_closed,
    is_corrupt,
    is_memory,
    opens_as_sqlite,
    said,
)
from .audit_key import KeyStore
from .audit_spend import unreadable_files
from .audit_structure import StructureMismatch, newer_schema, schema_cookie, structure_problem
from .audit_tamper import (
    UNMOVED,
    Kind,
    TamperNote,
    file_identity,
    newer_why,
    read_lost_at_quit,
    read_notes,
    record_note,
    set_aside_kept,
    unusable_path,
)
from .data_version import read_only
from .logging import get_logger

log = get_logger("tstd.audit_guard")

MEMORY = Path(":memory:")
IN_MEMORY_WHY = "a new audit.db could not be started either, so this run records in memory only"
#: Held for the whole of a set-aside, by every store in the process (review round 4).
SET_ASIDE_LOCK = threading.RLock()
_Failure = sqlite3.Error | StructureMismatch


def _unopened(failure: sqlite3.Error, path: Path) -> tuple[Kind, str]:
    """What a file that failed to open twice is, judged by its own content."""
    if not is_corrupt(failure) and opens_as_sqlite(path):
        return "tampered", f"it opens as SQLite but not as this build's audit log ({said(failure)})"
    return "damaged", f"SQLite cannot read it as a database ({said(failure)})"


class GuardedStore:
    """Owns the connection and its :class:`Chain`; see the module docstring."""

    _conn: sqlite3.Connection
    _chain: Chain

    def __init__(self, db_path: Path, key_store: KeyStore = "keychain") -> None:
        self._db_path = db_path
        # Where the integrity key is kept (``audit.key_store``), read once at start.
        self._key_store: KeyStore = key_store
        # Where rows go: the path, or memory once a new file could not be used.
        self._live = db_path
        self._cookie: int | None = None
        # The file the connection has open (device, inode), stat'ed when it was opened.
        self._identity: tuple[int, int] | None = None
        # Sessions this store recorded or saw, so a new database holds the
        # rows their later inserts refer to (sessions is a foreign key).
        self._known_sessions: dict[str, tuple[str, float]] = {}
        # How long a new connection waits on a lock while opening and
        # migrating, when not sqlite3's 5 s: shorter once closing
        # (tstd.audit_keep, review round 8). Once open, RUNNING_WAIT_MS.
        self._busy_ms: int | None = None
        self._open()
        self._ensure_structure(force=True)

    def _apply_migrations(self, conn: sqlite3.Connection) -> None:
        raise NotImplementedError

    def _connect(self) -> tuple[sqlite3.Connection, tuple[int, int] | None]:
        """A migrated connection to the path, and the file it has open.

        The path is stat'ed before SQLite opens it: if another file is put
        there in between, the two differ and the next check opens the path
        again, rather than taking the other file for the one open.
        """
        if self._guarded():
            self._clear_unusable()
        memory = is_memory(self._live)
        before = None if memory else file_identity(self._live)
        conn = connect(self._live, self._busy_ms)
        try:
            if self._busy_ms is not None:
                conn.execute(f"PRAGMA busy_timeout={self._busy_ms}")
            self._apply_migrations(conn)
            # Open and migrated: a running write waits briefly (round 10).
            # Closing's shorter wait stands.
            if self._busy_ms is None:
                conn.execute(f"PRAGMA busy_timeout={RUNNING_WAIT_MS}")
        except BaseException:
            conn.close()
            raise
        if memory:
            return conn, None
        return conn, before if before is not None else file_identity(self._live)

    def _clear_unusable(self) -> None:
        """Set aside what is at the path if it is not a writable regular file (round 7).

        SQLite is never pointed at it: a FIFO would block it, a directory or
        a 0400 file fails every write and check. If it cannot be renamed,
        this run records in memory, with a note.
        """
        with SET_ASIDE_LOCK:
            found = unusable_path(self._live)
            if found is None:
                return
            regular, why = found
            kind: Kind = "unusable"
            if regular:
                kind = "tampered" if opens_as_sqlite(self._live) else "damaged"
            kept = set_aside_kept(self._live, kind)
            folder = self._db_path.parent
            if kept is not None:
                record_note(folder, kept.name, why)
                return
            record_note(folder, "", f"{UNMOVED}: {why}")
            log.warning("a new audit log could not be started; this run records in memory")
            self._live = MEMORY

    def _adopt(self, conn: sqlite3.Connection, identity: tuple[int, int] | None) -> None:
        self._conn = conn
        folder = None if is_memory(self._live) else self._db_path.parent
        self._chain = Chain(conn, folder, self._key_store)
        self._identity = identity
        self._cookie = None

    def _open(self) -> None:
        self._adopt(*self._connect())

    def _current(self) -> bool:
        """The connection is open, on the file at the path now."""
        if is_memory(self._live):
            return not is_closed(self._conn)
        return file_identity(self._live) == self._identity and not is_closed(self._conn)

    def _drop(self) -> None:
        with contextlib.suppress(sqlite3.Error):
            self._conn.close()

    def _try_connect(self) -> sqlite3.Error | None:
        try:
            self._adopt(*self._connect())
        except sqlite3.Error as exc:
            if cannot_write(exc):
                raise
            return exc
        return None

    def _open_path(self) -> None:
        """Open the file at the path afresh and judge it by its own content. Hold the lock.

        Review round 6: the connection held before is closed first. Its file
        is no longer the log (moved, replaced, or its handle closed), so
        nothing is written through it and it is never judged: round 5 kept
        it after a failed reopen, and the next write went into an unlinked
        or kept file. A failed open is tried once more, so one passing
        error is not a changed file; if it fails again, that file is set
        aside, ``tampered`` when it opens as SQLite, ``damaged`` when not.
        A lock raises with no connection open: the next write tries again.
        """
        self._drop()
        failure = self._try_connect()
        if failure is not None:
            # The file this attempt opens is the one judged, and set aside.
            target = file_identity(self._live)
            failure = self._try_connect()
        if failure is not None:
            self._replace(*_unopened(failure, self._live), target)
            return
        try:
            found = self._problem()
        except sqlite3.Error as exc:
            if cannot_write(exc):
                raise
            self._replace(*self._verdict(exc), self._identity)
            return
        if found is not None:
            self._replace(found.kind, found.why, self._identity)
            return
        self._cookie = schema_cookie(self._conn)

    def _guarded(self) -> bool:
        return not is_memory(self._live) and read_only() is None

    def _problem(self) -> StructureMismatch | None:
        """What makes the open file not this build's log, and how to set it aside; or None.

        A schema version this build does not know is checked first: this
        build cannot judge that log (a newer step changes its structure), so
        it is set aside as ``newer``, never as tampered (TD-5421). Only
        data_version.json marks a whole folder newer, and then nothing is
        checked (:meth:`_guarded`).
        """
        claimed = newer_schema(self._conn)
        if claimed is not None:
            return StructureMismatch(newer_why(claimed), "newer")
        why = structure_problem(self._conn)
        return StructureMismatch(why) if why is not None else None

    def _ensure_structure(self, force: bool = False) -> None:
        """Check the structure if it may have changed; set the file aside if it is not ours."""
        if not self._guarded():
            return
        try:
            if not self._current():
                # Another opener set it aside, it was removed, something else
                # is at the path now, or the handle was closed: open the path.
                with SET_ASIDE_LOCK:
                    if not self._current():
                        self._open_path()
                return
            cookie = schema_cookie(self._conn)
            if not force and cookie == self._cookie:
                return
            found = self._problem()
        except sqlite3.Error as exc:
            if cannot_write(exc):
                raise
            self._recover(exc)
            return
        if found is None:
            self._cookie = cookie
            return
        self._recover(found)

    def _ensure_key_store(self) -> None:
        """Set aside the log the folder key signed, when due (:mod:`tstd.audit_folder_store`)."""

    def _verdict(self, failure: _Failure) -> tuple[Kind, str]:
        """What ``failure`` says about the file; re-raises it when it says nothing about it.

        A lock or an unwritable folder is not a changed file, and an insert
        that fails while the structure is intact is a real conflict.
        """
        if isinstance(failure, StructureMismatch):
            return failure.kind, failure.why
        if cannot_write(failure):
            raise failure
        if is_corrupt(failure):
            return "damaged", f"SQLite cannot read it as a database ({said(failure)})"
        try:
            # An insert that fails may be the structure (a unique index, a
            # sequence at its ceiling).
            found = self._problem()
        except sqlite3.Error as exc:
            if cannot_write(exc):
                raise failure from exc
            if not opens_as_sqlite(self._live):
                return "damaged", f"SQLite cannot read it as a database ({said(exc)})"
            return "tampered", f"its structure could not be read ({said(exc)})"
        if found is None:
            raise failure
        return found.kind, found.why

    def _recover(self, failure: _Failure) -> None:
        """Set the file aside for ``failure`` and go on in a new one, unless another opener did.

        ``failure`` is the open connection's: it is only believed while that
        connection's file is still the one at the path.
        """
        with SET_ASIDE_LOCK:
            if not self._current():
                self._open_path()
                return
            self._replace(*self._verdict(failure), self._identity)

    def _replace(self, kind: Kind, why: str, identity: tuple[int, int] | None) -> None:
        """Set the file ``identity`` aside as evidence and go on in a new one. Hold the lock.

        It is renamed only while it is still the file at the path.
        """
        self._drop()
        if identity is not None and file_identity(self._live) == identity:
            kept = set_aside_kept(self._live, kind)
            if kept is None:
                why = f"{UNMOVED}: {why}"
            record_note(self._db_path.parent, kept.name if kept is not None else "", why)
        self._start_new()

    def _start_new(self) -> None:
        try:
            self._open()
            usable = self._problem() is None
        except (sqlite3.Error, OSError) as exc:
            log.warning(
                "a new audit log could not be opened", extra={"extra_fields": {"error": str(exc)}}
            )
            usable = False
        if not usable:
            with contextlib.suppress(sqlite3.Error, AttributeError):
                self._conn.close()
            log.warning("a new audit log could not be started; this run records in memory")
            self._live = MEMORY
            self._open()
        else:
            self._cookie = schema_cookie(self._conn)

    def _land_kept(self) -> None:
        """Write the kept ops if they can be written now; :mod:`tstd.audit_keep` keeps them."""

    def _kept_spend(self) -> sqlite3.Connection | None:
        """The ``model_calls`` rows of kept, unwritten ops, in memory (:mod:`tstd.audit_keep`)."""
        return None

    def _kept_rows(self) -> sqlite3.Connection | None:
        """Every row of kept, unwritten ops, in memory, for the Audit view (TD-5421)."""
        return None

    def verify_chain(self) -> ChainReport:
        """Check the whole chain and name the first row that does not hold.

        The structure is checked first, and every audit.db set aside in
        this folder is reported, with each kept file that cannot be read.
        Can take a while on a large log and may wait on the keychain: call
        it from a worker thread.
        """
        try:
            self._ensure_structure()
            self._ensure_key_store()
            report = self._chain.verify()
        except sqlite3.Error as exc:
            # Another program holds audit.db locked before this log's chain
            # could begin, or when the structure check reconnects (review
            # rounds 12 and 13): not damage.
            # Nothing is checked; Doctor says so, with the writes waiting.
            if is_memory(self._live) or not cannot_write(exc):
                raise
            report = ChainReport(
                0, None, 0, None, 0, self._chain.key_state(), not_checked=said(exc)
            )
        if is_memory(self._db_path):
            return report
        folder = self._db_path.parent
        notes = read_notes(folder)
        if is_memory(self._live):
            notes += (TamperNote("", IN_MEMORY_WHY, ""),)
        unreadable = tuple(unreadable_files(folder, live_too=is_memory(self._live)))
        return replace(
            report,
            set_aside=notes,
            unreadable=unreadable,
            lost_at_quit=read_lost_at_quit(folder),
        )
