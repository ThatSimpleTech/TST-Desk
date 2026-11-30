"""Open the audit log so that a damaged one never stops the daemon (ERR2B-06).

The audit log records the work; nothing depends on it. A file that is not
a database or is cut short is kept aside as ``audit.db.damaged-<stamp>``
(its ``-wal`` and ``-shm`` under the same name), noted in
``audit.tampered.json`` like every set-aside, and a new log is started.
A data folder the daemon cannot write keeps this run's records in memory
only, and so does an audit.db a newer TST Desk migrated past this build's
last schema step (TD-5421): it is read, never judged or set aside. Either
way the
daemon starts, and its windows are told (``store_recovered``, store
``audit``).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .audit import AuditStore, audit_db_path
from .audit_conn import cannot_write, is_regular, open_read_only, said
from .audit_structure import newer_schema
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
    newer = _newer_schema_at(path)
    if newer is not None:
        # A newer TST Desk's log: read-only for this run, as a newer data
        # folder's is (UPGRADE-02). Not set aside: "tampered" means a broken
        # chain, not an older build (TD-5421). Spend and the Audit view read
        # it from disk; Doctor says it is not checked here.
        log.warning(
            "audit log written by a newer TST Desk; this run records in memory",
            extra={"extra_fields": {"schema_version": newer}},
        )
        store = AuditStore(MEMORY)
        store.newer_schema = newer
        return store, None
    try:
        store = AuditStore(path)
    except (sqlite3.Error, OSError) as exc:
        first = exc
    else:
        return store, None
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
    fields = {"error": error}
    log.warning("audit log damaged; a new one was started", extra={"extra_fields": fields})
    return store, Recovery(
        store="audit",
        kept_as=kept.name if kept is not None else path.name,
        from_backup=0,
        rebuilt=0,
        error=error,
    )


def _newer_schema_at(path: Path) -> int | None:
    """The schema version audit.db claims when this build does not know it; read-only."""
    if not is_regular(path):
        return None
    try:
        conn = open_read_only(path)
    except sqlite3.Error:
        return None  # judged by the normal open, which keeps a damaged file aside
    try:
        return newer_schema(conn)
    finally:
        conn.close()


def _in_memory(error: str) -> tuple[AuditStore, Recovery]:
    log.warning(
        "audit log cannot be opened; this run's records stay in memory",
        extra={"extra_fields": {"error": error}},
    )
    return AuditStore(MEMORY), Recovery(
        store="audit", kept_as="", from_backup=0, rebuilt=0, error=error, memory_only=True
    )
