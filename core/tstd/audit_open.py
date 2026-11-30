"""Open the audit log so that a damaged one never stops the daemon (ERR2B-06).

The audit log records the work; nothing depends on it. A file that is not
a database or is cut short is kept aside as ``audit.db.damaged-<stamp>``
(its ``-wal`` and ``-shm`` under the same name), noted in
``audit.tampered.json`` like every set-aside, and a new log is started.
A data folder the daemon cannot write keeps this run's records in memory
only. Either way the
daemon starts, and its windows are told (``store_recovered``, store
``audit``).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .audit import AuditStore, audit_db_path
from .audit_conn import cannot_write, said
from .audit_tamper import UNMOVED, note_earlier_kept, record_note, set_aside_kept
from .logging import get_logger
from .store_recovery import Recovery

log = get_logger("tstd.audit_open")

#: The path sqlite reads as a database held in memory only.
MEMORY = Path(":memory:")


def open_audit_store(
    data_dir: Path, *, earlier_version: bool = False
) -> tuple[AuditStore, Recovery | None]:
    """The daemon's audit store, and what was done to open it, if anything.

    ``earlier_version``: the folder was last run by a version before the
    hash chain, so each kept file it left goes into the note (review round 5).
    """
    path = audit_db_path(data_dir)
    if earlier_version:
        note_earlier_kept(data_dir)
    try:
        store = AuditStore(path)
    except (sqlite3.Error, OSError) as exc:
        first = exc
    else:
        return _replayed(store), None
    error = str(first)
    if isinstance(first, OSError) or (isinstance(first, sqlite3.Error) and cannot_write(first)):
        return _in_memory(error)
    # Its -wal and -shm keep their endings beside it, so the copy opens with
    # its WAL and the spend in it is still read (TD-5420, round 4).
    kept = set_aside_kept(path, "damaged")
    # Noted like every other set-aside, so Doctor names it after a restart
    # (review round 5: one damaged at start had no note).
    why = f"SQLite could not open it as the audit log when TST Desk started ({said(error)})"
    record_note(
        data_dir, kept.name if kept is not None else "", why if kept else f"{UNMOVED}: {why}"
    )
    try:
        store = AuditStore(path)
    except (sqlite3.Error, OSError) as exc:
        return _in_memory(f"{error}; then {exc}")
    _replayed(store)
    fields = {"error": error}
    log.warning("audit log damaged; a new one was started", extra={"extra_fields": fields})
    return store, Recovery(
        store="audit",
        kept_as=kept.name if kept is not None else path.name,
        from_backup=0,
        rebuilt=0,
        error=error,
    )


def _replayed(store: AuditStore) -> AuditStore:
    """``store``, with the writes kept at the last close written first (review round 7).

    Outside the open's ``try``: nothing it raises may set the new log aside.
    """
    store.replay_journal()
    return store


def _in_memory(error: str) -> tuple[AuditStore, Recovery]:
    log.warning(
        "audit log cannot be opened; this run's records stay in memory",
        extra={"extra_fields": {"error": error}},
    )
    return AuditStore(MEMORY), Recovery(
        store="audit", kept_as="", from_backup=0, rebuilt=0, error=error, memory_only=True
    )
