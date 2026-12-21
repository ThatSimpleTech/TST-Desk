"""The takeover watcher: one thread feeding the person's input to the guard.

It listens only while the guard says input matters (an agent is driving,
or a second Escape may follow), and sleeps on an event otherwise, so an idle
session costs nothing. See :mod:`tst_cu_mcp.takeover` for the rules.
"""

from __future__ import annotations

import logging
import select
import threading
from collections.abc import Callable
from typing import Protocol

from tst_cu_mcp.takeover import RealInput, TakeoverGuard

log = logging.getLogger("tst_cu_mcp.takeover")

#: How often the watcher re-checks arming while it listens.
POLL_SECONDS = 0.1


class InputSource(Protocol):
    """The person's input on one platform. Used only by the watcher thread."""

    def fileno(self) -> int:
        """A descriptor that becomes readable when events arrive."""
        ...

    def listen(self, on: bool) -> frozenset[int]:
        """Start or stop receiving events; on start, the keys already held."""
        ...

    def read(self) -> list[RealInput]:
        """Every event that has arrived, without blocking."""
        ...

    def close(self) -> None: ...


class Watcher:
    """The thread that feeds one input source to the guard."""

    def __init__(
        self,
        guard: TakeoverGuard,
        open_source: Callable[[], InputSource],
        *,
        poll: float = POLL_SECONDS,
    ) -> None:
        self._guard = guard
        self._open = open_source
        self._poll = poll
        self._wake = threading.Event()
        self._halt = threading.Event()
        self.thread: threading.Thread | None = None
        #: Why the source could not run; the feature is then off for this process.
        self.failure: str | None = None

    def start(self) -> None:
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, name="cu-takeover", daemon=True)
            self.thread.start()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._halt.set()
        self._wake.set()
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(timeout=2.0)

    def _run(self) -> None:
        try:
            source = self._open()
        except Exception as exc:
            self.failure = str(exc) or type(exc).__name__
            log.warning("takeover is off: %s", self.failure)
            return
        try:
            self._loop(source)
        except Exception as exc:
            self.failure = str(exc) or type(exc).__name__
            log.warning("takeover stopped listening: %s", self.failure)
        finally:
            try:
                source.close()
            except Exception:
                log.debug("takeover source did not close cleanly", exc_info=True)

    def _loop(self, source: InputSource) -> None:
        listening = False
        while not self._halt.is_set():
            wanted = self._guard.listening()
            if wanted != listening:
                held = source.listen(wanted)
                if wanted:
                    self._guard.start_listening(held)
                listening = wanted
            if not listening:
                # Nothing to watch: sleep until the next action arms it.
                self._wake.wait()
                self._wake.clear()
                continue
            select.select([source.fileno()], [], [], self._poll)
            events = source.read()
            if events:
                cfg = self._guard.switches()
                for event in events:
                    self._guard.feed(event, cfg)


__all__ = ["POLL_SECONDS", "InputSource", "Watcher"]
