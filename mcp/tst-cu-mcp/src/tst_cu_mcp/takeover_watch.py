"""The takeover watcher: one thread feeding the person's input to the guard.

It receives all input while an agent drives, only key events otherwise (for
double Escape), and nothing when neither matters, sleeping until the next
action. See :mod:`tst_cu_mcp.takeover` for the rules.
"""

from __future__ import annotations

import logging
import os
import select
import threading
from collections.abc import Callable
from contextlib import suppress
from typing import Protocol

from tst_cu_mcp.takeover import DisplayGone, Listening, RealInput, TakeoverGuard

log = logging.getLogger("tst_cu_mcp.takeover")

#: How often the watcher re-checks arming while it listens.
POLL_SECONDS = 0.1


class InputSource(Protocol):
    """The person's input on one platform. Used only by the watcher thread."""

    def fileno(self) -> int:
        """A descriptor that becomes readable when events arrive."""
        ...

    def listen(self, what: Listening) -> frozenset[int]:
        """Receive *what* from now on. Starting from off, returns the keys already held."""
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
        self._halt = threading.Event()
        # A pipe, not an Event: a wake must also cut short the wait on the source.
        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_r, False)
        os.set_blocking(self._wake_w, False)
        self._pipe_lock = threading.Lock()
        self._pipe_open = True
        self.thread: threading.Thread | None = None
        #: Why the source could not run; the feature is then off for this process,
        #: unless only its display went: the next action then starts a new watcher.
        self.failure: str | None = None
        self.display_gone = False

    def start(self) -> None:
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, name="cu-takeover", daemon=True)
            self.thread.start()

    def wake(self) -> None:
        with self._pipe_lock:
            if self._pipe_open:
                # A full pipe already holds a wake.
                with suppress(BlockingIOError):
                    os.write(self._wake_w, b"\0")

    def stop(self) -> None:
        self._halt.set()
        self.wake()
        if self.thread is None:
            self._close_pipe()
        elif self.thread is not threading.current_thread():
            self.thread.join(timeout=2.0)

    def _close_pipe(self) -> None:
        with self._pipe_lock:
            if not self._pipe_open:
                return
            self._pipe_open = False
            os.close(self._wake_r)
            os.close(self._wake_w)

    def _run(self) -> None:
        try:
            try:
                source = self._open()
            except Exception as exc:
                self._failed(exc)
                log.warning("takeover is off: %s", self.failure)
                return
            try:
                self._loop(source)
            except Exception as exc:
                self._failed(exc)
                log.warning("takeover stopped listening: %s", self.failure)
            finally:
                try:
                    source.close()
                except Exception:
                    log.debug("takeover source did not close cleanly", exc_info=True)
        finally:
            self._close_pipe()

    def _failed(self, exc: Exception) -> None:
        self.failure = str(exc) or type(exc).__name__
        self.display_gone = isinstance(exc, DisplayGone)

    def _loop(self, source: InputSource) -> None:
        level: Listening = "off"
        while not self._halt.is_set():
            wanted = self._guard.listening()
            if wanted != level:
                held = source.listen(wanted)
                if level == "off":
                    self._guard.start_listening(held)
                elif wanted == "all":
                    self._guard.start_pointer()
                level = wanted
            if level == "off":
                # Nothing to watch: sleep until the next action wakes it.
                select.select([self._wake_r], [], [])
                self._drain_wake()
                continue
            ready, _, _ = select.select([source.fileno(), self._wake_r], [], [], self._poll)
            if self._wake_r in ready:
                self._drain_wake()
            events = source.read()
            if events:
                cfg = self._guard.switches()
                for event in events:
                    self._guard.feed(event, cfg)

    def _drain_wake(self) -> None:
        with suppress(BlockingIOError):
            os.read(self._wake_r, 4096)


__all__ = ["POLL_SECONDS", "InputSource", "Watcher"]
