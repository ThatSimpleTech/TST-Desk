"""The person takes the computer back: physical takeover and double Escape.

Ported from DeskDive's owner/intervention logic. The person's own input
engages the machine-wide stop-file:

* while an agent is driving the screen, a mouse move past
  :data:`DEADBAND_PX`, a mouse button or wheel, or a key press, with
  :data:`~tst_cu_mcp.safety.PAUSED_REASON` (``takeover.enabled``);
* at any time while the server runs, two Escape presses within
  :data:`DOUBLE_ESCAPE_SECONDS`, with
  :data:`~tst_cu_mcp.safety.STOPPED_REASON`, replacing a pause
  (``takeover.double_escape``).

The person resumes with TST Desk's Resume button (it removes the file).

"Driving" is armed from the moment a pointer or keyboard action passes its
checks until :data:`UNBRACKETED_LINGER_SECONDS` after the last one ended.
Screenshots, reads and the background accessibility tools never arm it: the
person is meant to keep using the computer then. A takeover disarms until the
next action, which can only run after Resume.

The input source decides what is the agent's own input (marked
``synthetic``); this module never sees the OS. Only Linux X11 has a source
today (:mod:`tst_cu_mcp.backends.linux_xinput`); elsewhere the feature is
off and ``health`` says why. The watcher thread
(:mod:`tst_cu_mcp.takeover_watch`) starts with the server
(:func:`start_watching`) while double Escape is on, else on the first action;
never at import. While no agent drives, it receives key events only.
"""

from __future__ import annotations

import logging
import math
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from tst_cu_mcp import safety
from tst_cu_mcp.config import Config
from tst_cu_mcp.overlay.control import UNBRACKETED_LINGER_SECONDS

if TYPE_CHECKING:
    from tst_cu_mcp.takeover_watch import InputSource, Watcher

log = logging.getLogger("tst_cu_mcp.takeover")

#: A real pointer move smaller than this (pixels, summed) is a bump, not a takeover.
DEADBAND_PX = 6.0
#: Two real Escape presses this close together stop the session.
DOUBLE_ESCAPE_SECONDS = 0.35

#: What the watcher receives: nothing, key events only, or all input.
Listening = Literal["off", "keys", "all"]


class TakeoverUnavailable(RuntimeError):
    """This session has no way to tell the person's input from ours."""


class DisplayGone(TakeoverUnavailable):
    """The display to watch cannot be reached. Another one can come, after a new login."""


@dataclass(frozen=True)
class RealInput:
    """One input event, already classified by its source."""

    kind: Literal["motion", "button", "wheel", "key"]
    pressed: bool = True
    dx: float = 0.0
    dy: float = 0.0
    #: Keycode for keys, button number for buttons.
    code: int = 0
    escape: bool = False
    #: The OS flagged a key press as auto-repeat.
    repeat: bool = False
    #: Made by this server (or another injector), not by the person.
    synthetic: bool = False


class TakeoverGuard:
    """The rules: arming, deadband, key edges, double Escape. No threads, no OS."""

    def __init__(
        self,
        *,
        engage: Callable[[str], None],
        switches: Callable[[], Config] | None = None,
        clock: Callable[[], float] = time.monotonic,
        linger: float = UNBRACKETED_LINGER_SECONDS,
        deadband: float = DEADBAND_PX,
        escape_window: float = DOUBLE_ESCAPE_SECONDS,
    ) -> None:
        self._engage = engage
        self._switches = switches or safety.active_config
        self._clock = clock
        self._linger = linger
        self._deadband = deadband
        self._escape_window = escape_window
        self._lock = threading.Lock()
        self._in_flight = 0
        self._last_end: float | None = None
        self._paused = False
        self._last_escape: float | None = None
        self._moved = (0.0, 0.0)
        self._keys_down: set[int] = set()
        #: Takeovers so far; an action compares it with its start value.
        self.trips = 0
        self.reason: str | None = None

    # -- arming (tool thread) ----------------------------------------------

    def action_started(self) -> int:
        """An action is about to drive. Returns the token for :meth:`cut_short`."""
        with self._lock:
            self._in_flight += 1
            self._paused = False
            return self.trips

    def action_ended(self) -> None:
        with self._lock:
            self._in_flight = max(0, self._in_flight - 1)
            if not self._paused:
                self._last_end = self._clock()

    def cut_short(self, token: int) -> str | None:
        """The model-facing message if a takeover happened since *token*."""
        with self._lock:
            if self.trips == token:
                return None
            reason = self.reason
        return safety.person_message(reason, partway=True)

    def armed(self) -> bool:
        with self._lock:
            return self._armed()

    def _armed(self) -> bool:
        if self._paused:
            return False
        if self._in_flight:
            return True
        return self._last_end is not None and self._clock() - self._last_end < self._linger

    # -- input (watcher thread) --------------------------------------------

    def switches(self) -> Config:
        return self._switches()

    def listening(self) -> Listening:
        """What input matters now: all of it while armed, else keys for double Escape."""
        cfg = self._switches()
        if cfg.takeover_enabled and self.armed():
            return "all"
        return "keys" if cfg.takeover_double_escape else "off"

    def start_listening(self, held_keys: Iterable[int]) -> None:
        """A fresh listen: keys already down are not presses, motion starts at zero."""
        with self._lock:
            self._keys_down = set(held_keys)
            self._moved = (0.0, 0.0)

    def start_pointer(self) -> None:
        """Pointer input joins a listen already under way: motion starts at zero."""
        with self._lock:
            self._moved = (0.0, 0.0)

    def feed(self, event: RealInput, cfg: Config | None = None) -> str | None:
        """Apply one event. Returns the reason it engaged, if it engaged one.

        *cfg* lets a caller read the switches once for a batch of events.
        """
        cfg = cfg if cfg is not None else self._switches()
        with self._lock:
            reason = self._decide(event, cfg)
            if reason is None:
                return None
            self._paused = True
            self._last_end = None
            self._moved = (0.0, 0.0)
            self.trips += 1
            self.reason = reason
        try:
            self._engage(reason)
        except Exception:
            log.exception("takeover could not write the stop-file")
        return reason

    def _decide(self, event: RealInput, cfg: Config) -> str | None:
        if event.kind == "key" and not event.pressed:
            # Our own releases count here too, so a key we held when the
            # listen began does not stay marked as down.
            self._keys_down.discard(event.code)
            return None
        if event.synthetic:
            return None
        armed = self._armed()
        if event.kind == "key":
            if event.repeat or event.code in self._keys_down:
                return None
            self._keys_down.add(event.code)
            if event.escape and cfg.takeover_double_escape:
                last = self._last_escape
                if last is not None and self._clock() - last <= self._escape_window:
                    self._last_escape = None
                    return safety.STOPPED_REASON
                self._last_escape = self._clock()
            return safety.PAUSED_REASON if armed and cfg.takeover_enabled else None
        if not (armed and cfg.takeover_enabled):
            return None
        if event.kind == "motion":
            dx, dy = self._moved[0] + event.dx, self._moved[1] + event.dy
            if math.hypot(dx, dy) <= self._deadband:
                self._moved = (dx, dy)
                return None
        elif event.kind == "button" and not event.pressed:
            return None
        return safety.PAUSED_REASON


# -- the process-wide instance ----------------------------------------------

_SETUP = threading.Lock()
_GUARD: TakeoverGuard | None = None
_WATCHER: Watcher | None = None
_ACTION = threading.local()


def _engage(reason: str) -> None:
    path = safety.engage_stop(reason, replace=reason == safety.STOPPED_REASON)
    log.warning("computer use %s (stop-file %s)", reason, path)


def guard() -> TakeoverGuard:
    global _GUARD
    with _SETUP:
        if _GUARD is None:
            _GUARD = TakeoverGuard(engage=_engage)
        return _GUARD


def _source_factory() -> Callable[[], InputSource] | None:
    """The input source for this session, or None where none can work."""
    if not sys.platform.startswith("linux"):
        return None
    from tst_cu_mcp.backends.linux import linux_session_kind

    if linux_session_kind() != "x11":
        return None
    from tst_cu_mcp.backends.linux_xinput import X11RawInput

    return X11RawInput


def _unavailable_reason() -> str | None:
    if not sys.platform.startswith("linux"):
        return "not available on this platform yet"
    from tst_cu_mcp.backends.linux import linux_session_kind

    if linux_session_kind() != "x11":
        return "needs an X11 session"
    watcher = _WATCHER
    if watcher is not None and watcher.failure:
        return watcher.failure
    return None


def _ensure_watcher(g: TakeoverGuard) -> None:
    global _WATCHER
    cfg = safety.active_config()
    if not (cfg.takeover_enabled or cfg.takeover_double_escape):
        return
    with _SETUP:
        if _WATCHER is None or _WATCHER.display_gone:
            factory = _source_factory()
            if factory is None:
                return
            from tst_cu_mcp.takeover_watch import Watcher

            _WATCHER = Watcher(g, factory)
            _WATCHER.start()
        watcher = _WATCHER
    watcher.wake()


def start_watching() -> None:
    """Watch for double Escape from now on, if it is on and this session can.

    The stdio server calls it at start; an embedder that drives in-process
    calls it once when it sets up. Never raises.
    """
    try:
        if safety.active_config().takeover_double_escape:
            _ensure_watcher(guard())
    except Exception:
        log.warning("takeover watcher did not start", exc_info=True)


@contextmanager
def driving() -> Iterator[None]:
    """Bracket one action that drives the pointer or keyboard."""
    g = guard()
    _ACTION.token = g.action_started()
    try:
        _ensure_watcher(g)
    except Exception:
        log.warning("takeover watcher did not start", exc_info=True)
    try:
        yield
    finally:
        _ACTION.token = None
        g.action_ended()


def checkpoint() -> None:
    """Raise if the person took over since this thread's action started.

    Backends call it between the events of a long action; whatever the
    action holds is released by the caller's ``finally``.
    """
    g = _GUARD
    token = getattr(_ACTION, "token", None)
    if g is None or token is None:
        return
    message = g.cut_short(token)
    if message is not None:
        raise safety.KillSwitchEngaged(message)


def status() -> dict[str, Any]:
    """For ``health``: the switches, and whether this session can honour them."""
    cfg = safety.active_config()
    report: dict[str, Any] = {
        "enabled": cfg.takeover_enabled,
        "double_escape": cfg.takeover_double_escape,
    }
    reason = _unavailable_reason()
    report["available"] = reason is None
    if reason is not None:
        report["reason"] = reason
    return report


def reset() -> None:
    """Stop the watcher and forget all state (tests)."""
    global _GUARD, _WATCHER
    with _SETUP:
        watcher, _WATCHER, _GUARD = _WATCHER, None, None
    if watcher is not None:
        watcher.stop()
    _ACTION.token = None


__all__ = [
    "DEADBAND_PX",
    "DOUBLE_ESCAPE_SECONDS",
    "DisplayGone",
    "Listening",
    "RealInput",
    "TakeoverGuard",
    "TakeoverUnavailable",
    "checkpoint",
    "driving",
    "guard",
    "reset",
    "start_watching",
    "status",
]
