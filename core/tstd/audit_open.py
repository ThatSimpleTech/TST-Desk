"""Open the audit log so that a damaged one never stops the daemon (ERR2B-06).

The audit log records the work; nothing depends on it. A file that is not
a database or is cut short is kept aside as ``audit.db.damaged-<stamp>``
(its ``-wal`` and ``-shm`` under the same name) and a new log is started.
A data folder the daemon cannot write keeps this run's records in memory
only. Either way the
daemon starts, and its windows are told (``store_recovered``, store
``audit``).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .audit import AuditStore, audit_db_path
from .audit_conn import cannot_write
from .audit_tamper import set_aside_kept
from .logging import get_logger
from .store_recovery import Recovery

log = get_logger("tstd.audit_open")

#: The path sqlite reads as a database held in memory only.
MEMORY = Path(":memory:")


def open_audit_store(data_dir: Path) -> tuple[AuditStore, Recovery | None]:
    """The daemon's audit store, and what was done to open it, if anything."""
    path = audit_db_path(data_dir)
    try:
        return AuditStore(path), None
    except (sqlite3.Error, OSError) as exc:
        first = exc
    error = str(first)
    if isinstance(first, OSError) or (isinstance(first, sqlite3.Error) and cannot_write(first)):
        return _in_memory(error)
    # Its -wal and -shm keep their endings beside it, so the copy opens with
    # its WAL and the spend in it is still read (TD-5420, round 4).
    kept = set_aside_kept(path, "damaged")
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


def _in_memory(error: str) -> tuple[AuditStore, Recovery]:
    log.warning(
        "audit log cannot be opened; this run's records stay in memory",
        extra={"extra_fields": {"error": error}},
    )
    return AuditStore(MEMORY), Recovery(
        store="audit", kept_as="", from_backup=0, rebuilt=0, error=error, memory_only=True
    )
