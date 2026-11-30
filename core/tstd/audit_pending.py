"""Audit writes a lock on the path kept from landing (TD-5420, review round 6).

When the audit store opens the file at its path afresh (another opener set
the old one aside, or it was replaced) and the path is locked, the write is
neither dropped nor sent anywhere else: it is kept here, the lock is
raised, and it is written first on the next write, into whatever file is
then at the path.
"""

from __future__ import annotations

import sqlite3
import threading
from collections import deque
from collections.abc import Callable

from .audit_conn import cannot_write
from .audit_insert import ChainTx
from .audit_structure import StructureMismatch
from .logging import get_logger

log = get_logger("tstd.audit_pending")

#: Writes kept at most; past it the oldest is dropped, with a warning.
MAX_PENDING = 10_000
Op = Callable[[ChainTx], object]


class PendingWrites:
    """Kept writes, oldest first; safe to use from any thread."""

    def __init__(self) -> None:
        self._ops: deque[Op] = deque()
        self._lock = threading.RLock()

    def __len__(self) -> int:
        return len(self._ops)

    def keep(self, op: Op) -> None:
        with self._lock:
            if len(self._ops) >= MAX_PENDING:
                self._ops.popleft()
                log.warning("an audit write kept through a lock was dropped: too many were kept")
            self._ops.append(op)

    def land(self, write: Callable[[Op], object], then: Op) -> None:
        """Write each kept op with ``write``; a lock again keeps them and ``then``, and raises.

        A kept op that fails otherwise is logged and not kept: retrying it
        would stop every later write.
        """
        with self._lock:
            while self._ops:
                op = self._ops.popleft()
                try:
                    write(op)
                except (sqlite3.Error, StructureMismatch) as exc:
                    if isinstance(exc, sqlite3.Error) and cannot_write(exc):
                        self._ops.appendleft(op)
                        self.keep(then)
                        raise
                    log.warning(
                        "an audit write kept through a lock could not be recorded",
                        extra={"extra_fields": {"error": str(exc)}},
                    )

    def discard(self) -> None:
        """Say how many kept writes are lost: the store is closing."""
        with self._lock:
            if self._ops:
                log.warning(
                    "audit writes kept through a lock were not recorded before closing",
                    extra={"extra_fields": {"count": len(self._ops)}},
                )
                self._ops.clear()
