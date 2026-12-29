"""The thread that makes full copies of linked big files, for the undo store (TD-5585)."""

from __future__ import annotations

import contextlib
import os
import sys
import threading
from collections import deque

from .logging import get_logger
from .undo_big import BigFiles

log = get_logger(__name__)


class Copier:
    """One thread that turns links into full copies, one file at a time, at low priority."""

    def __init__(self) -> None:
        self._queue: deque[tuple[BigFiles, int]] = deque()
        self._changed = threading.Condition()
        self._now: BigFiles | None = None
        self._thread: threading.Thread | None = None

    def add(self, big: BigFiles) -> None:
        """See to every link of *big* that has no copy yet."""
        links = big.links()
        if not links or big.closing.is_set():
            return
        with self._changed:
            known = {n for b, n in self._queue if b is big}
            self._queue.extend((big, n) for n in links if n not in known)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="undo-copies", daemon=True)
                self._thread.start()

    def forget(self, big: BigFiles) -> None:
        """Copy nothing more for *big*, and return once the copy under way has let go."""
        big.closing.set()
        with self._changed:
            self._queue = deque((b, n) for b, n in self._queue if b is not big)
            self._changed.wait_for(lambda: self._now is not big)

    def settle(self, timeout: float | None = None) -> bool:
        """Wait until every copy is made; False when the time ran out first."""
        with self._changed:
            return self._changed.wait_for(lambda: self._thread is None, timeout)

    def _run(self) -> None:
        if sys.platform == "linux":  # there a thread has a priority of its own
            with contextlib.suppress(OSError):
                os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        while True:
            with self._changed:
                self._now = None
                if not self._queue:
                    self._thread = None
                self._changed.notify_all()
                if self._thread is None:
                    return
                big, number = self._queue.popleft()
                self._now = big
            try:
                ended = big.copy(number, big.closing.is_set)
            except Exception as e:  # a copy must never end the thread, nor the engine
                ended = f"{type(e).__name__}: {e}"
            if ended == "room" and big.told_room:  # it is tried again after each look
                continue
            big.told_room = ended == "room"
            if ended not in ("done", "stopped"):
                log.info("undo copy", extra={"extra_fields": {"file": number, "ended": ended}})


__all__ = ["Copier"]
