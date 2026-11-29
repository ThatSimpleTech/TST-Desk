"""A heartbeat while the daemon starts, so the host waits on progress, not a clock.

The host gave up on a daemon that had not written port.json within 30
seconds, and a long-used install (183 chats) took longer than that in 0.5.4
and 0.5.5. From the moment the process starts until port.json exists, this
rewrites ``starting.json`` in the data folder every couple of seconds with
the pid, the phase and the time. The host keeps waiting while it is fresh,
up to a generous ceiling, and still fails fast on a daemon that never beats.

The audit of 0.5.8: the beat came from its own thread, so it said only that
the process existed. A daemon stuck before listening was waited on for the
whole ceiling. It now carries ``progress``, a count the daemon's own work
advances, and only when a start step ends: each store opened, each MCP
server started, each chat revived (TD-5396; 0.5.10 also ticked it once a
second, which a start stuck on an await kept doing). It lasts until every
chat is revived, and the host treats 30 seconds without the count moving
as a hang, before the port opens or after.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from pathlib import Path

FILE_NAME = "starting.json"
BEAT_SECONDS = 1.0


class StartHeartbeat:
    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / FILE_NAME
        self.phase = "starting"
        self.progress = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="start-heartbeat", daemon=True)

    def start(self) -> StartHeartbeat:
        self._beat()
        self._thread.start()
        return self

    def advance(self, phase: str | None = None) -> None:
        """The daemon did some work: the count moves, and the phase if given."""
        self.progress += 1
        if phase is not None:
            self.phase = phase

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def stop(self) -> None:
        """Every chat is revived: the host no longer needs a heartbeat.

        The beat thread is joined before the file goes, so a beat already
        under way cannot write it back with a count that then never moves,
        which the host would read as a hang (TD-5383 review).
        """
        self._stop.set()
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=5)
        with contextlib.suppress(OSError):
            self.path.unlink()

    def _run(self) -> None:
        while not self._stop.wait(BEAT_SECONDS):
            self._beat()

    def _beat(self) -> None:
        if self._stop.is_set():
            return
        body = json.dumps(
            {"pid": os.getpid(), "phase": self.phase, "progress": self.progress, "at": time.time()}
        )
        tmp = self.path.with_name(f".{FILE_NAME}.{os.getpid()}.tmp")
        try:
            tmp.write_text(body, encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            with contextlib.suppress(OSError):
                tmp.unlink()
