"""Audit write ops a lock kept from landing (TD-5420, review rounds 6 to 8).

When any lock or busy error is raised anywhere in a write op (opening the
path, checking its structure, the transaction itself), the whole op is
kept here, in memory, in order, and the error is raised. The kept ops are
written, oldest first, before the next write; a lock again keeps the new op
behind them. A spend read counts them (:func:`tstd.audit_ops.kept_spend`).

They are kept only while TST Desk runs (round 8 withdrew the round-7 file
that carried them across a restart). Close tries them once more, briefly;
what still cannot be written then is lost, and only how many and when is
noted (:func:`tstd.audit_tamper.record_lost_at_quit`). Nothing is dropped
silently: an op that could not be kept (the cap) or can never be written
is counted, and Doctor fails naming how many.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Iterator

from .audit_ops import WriteOp
from .logging import get_logger

log = get_logger("tstd.audit_pending")

#: Write ops kept at most; past it a new one cannot be kept, and is counted.
MAX_PENDING = 10_000


class PendingWrites:
    """Kept write ops, oldest first, and how many could not be kept; thread-safe."""

    def __init__(self) -> None:
        self._ops: deque[WriteOp] = deque()
        self._lock = threading.RLock()
        #: Ops that could not be kept, or could never be written: Doctor fails on it.
        self.lost = 0

    def __len__(self) -> int:
        return len(self._ops)

    def __iter__(self) -> Iterator[WriteOp]:
        with self._lock:
            return iter(list(self._ops))

    def keep(self, op: WriteOp) -> bool:
        """Keep ``op``; False when it was lost instead (too many are waiting)."""
        with self._lock:
            if len(self._ops) >= MAX_PENDING:
                self.lose(1, "an audit write could not be kept: too many are waiting")
                return False
            self._ops.append(op)
            return True

    def head(self) -> WriteOp | None:
        with self._lock:
            return self._ops[0] if self._ops else None

    def done(self, op: WriteOp) -> None:
        """``op``, the oldest, was written (or counted lost): drop it from the queue."""
        with self._lock:
            if self._ops and self._ops[0] is op:
                self._ops.popleft()

    def lose(self, count: int, why: str) -> None:
        with self._lock:
            self.lost += count
        log.warning(why, extra={"extra_fields": {"count": count}})

    def clear(self) -> list[WriteOp]:
        with self._lock:
            ops = list(self._ops)
            self._ops.clear()
            return ops
