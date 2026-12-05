"""One paired computer as the hub sees it, with its control link (TD-5015).

The control link runs while a viewer is connected. It carries presence
and last-seen, asks for the computer's own ``session_list`` (every 30 s,
on connect, and 1 s after a row event on a lane), and carries approvals
sent while no lane is open. Answers on one socket arrive in send order,
so ``routes`` says who each ``session_list`` or ``error`` is for.

It also asks for the computer's Code feed, on connect and every 30 s
(TD-5440). That answer is a ``code_feed``, or an ``error`` whose
``in_reply_to`` is ``get_code_feed`` from a computer that predates the
feed, so it never takes a place in ``routes``.
"""

from __future__ import annotations

import asyncio
import json
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import ValidationError

from .bridge_link import UpstreamLink
from .bridge_wire import rewrite_from_remote
from .code_feed import DeltaGap, apply_delta, make_delta
from .logging import get_logger, known_secrets_count
from .machines import MachineRecord
from .protocol import CodeFeed, MachineStatus, MachineSummary, scrub_wire_json

log = get_logger("tstd.bridge")

_LIST_SESSIONS = json.dumps({"type": "list_sessions"})
_GET_CODE_FEED_TYPE = "get_code_feed"
_GET_CODE_FEED = json.dumps({"type": _GET_CODE_FEED_TYPE})


@dataclass(frozen=True)
class Timings:
    """The hub's clocks. Tests shrink them; production uses the defaults."""

    refresh_seconds: float = 30.0  # control link asks for rows this often
    linger_seconds: float = 60.0  # links stay up this long after the last viewer
    lane_idle_seconds: float = 300.0  # a lane with nothing attached closes
    queue_seconds: float = 10.0  # a verb waits this long for its lane
    queue_limit: int = 64  # and at most this many wait
    debounce_seconds: float = 1.0  # row refresh after a row event


DEFAULT_TIMINGS = Timings()


@dataclass
class Route:
    """One thing sent on a control link that expects an answer.

    ``viewer`` None is a ``list_sessions`` marker; otherwise an approval
    sent for that viewer, answered by nothing or by one ``error``.
    """

    viewer: Any
    session_id: str | None = None


class MachineHost(Protocol):
    """What a computer's state needs from the bridge that owns it."""

    timings: Timings

    def new_link(
        self,
        machine: MachineState,
        role: str,
        on_open: Callable[[], Awaitable[None]],
        on_frame: Callable[[dict[str, Any]], Awaitable[None]],
        on_status: Callable[[], None] | None,
    ) -> UpstreamLink: ...

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> None: ...

    async def deliver(self, viewer: Any, payload: str) -> None: ...

    def set_rows(
        self, machine: MachineState, rows: list[dict[str, Any]], requester: Any
    ) -> None: ...

    def set_feed(self, machine: MachineState, payload: str, delta: str | None = None) -> None: ...

    def machines_changed(self) -> None: ...

    def wake_lanes(self, mch: str) -> None: ...


class MachineState:
    """One paired computer: record, control link, cached rows, status."""

    def __init__(self, record: MachineRecord, host: MachineHost) -> None:
        self.record = record
        self._host = host
        self.link: UpstreamLink | None = None
        self.rows: list[dict[str, Any]] = []
        # TD-5440: the last code_feed from this computer, ready for viewers,
        # and whether a request for it is unanswered on the control link.
        self.feed: str | None = None
        self._feed_asked = False
        # TD-5442: the whole feed held (for the next delta), when the computer's feed has versions,
        # and how many secrets the scrubber knew when viewers were last sent this computer's feed.
        self.feed_held: CodeFeed | None = None
        self._feed_secrets = known_secrets_count()
        self.status: MachineStatus = "connecting"
        self.detail: str | None = None
        self.routes: deque[Route] = deque()
        self._refresh: asyncio.TimerHandle | None = None

    @property
    def mch(self) -> str:
        return self.record.id

    @property
    def name(self) -> str:
        return self.record.name

    def current_status(self) -> tuple[MachineStatus, str | None]:
        if self.link is not None:
            return self.link.status, self.link.detail
        return self.status, self.detail

    def summary(self, *, own_machine_id: str | None, include_address: bool) -> MachineSummary:
        record = self.record
        status, detail = self.current_status()
        return MachineSummary(
            id=record.id,
            name=record.name,
            host=record.host if include_address else None,
            port=record.port if include_address else None,
            status=status,
            last_seen=record.last_seen,
            paired_at=record.paired_at,
            same_computer=own_machine_id is not None and record.machine_id == own_machine_id,
            detail=detail,
        )

    # ── the control link ──────────────────────────────────────────────

    def start_control(self) -> None:
        if self.link is not None and self.link.running:
            return
        self.link = self._host.new_link(
            self, "control", self._on_open, self._on_frame, self._host.machines_changed
        )
        self.link.start()

    async def stop_control(self) -> None:
        link, self.link = self.link, None
        if self._refresh is not None:
            self._refresh.cancel()
            self._refresh = None
        self.routes.clear()
        self._feed_asked = False
        if link is not None:
            self.status, self.detail = link.status, link.detail
            if self.status == "connected":
                self.status = "connecting"
            await link.stop()

    def reset_backoff(self) -> None:
        """ "Try now": dial again, parked or not."""
        if self.link is not None:
            self.link.reset_backoff()

    def nudge(self) -> None:
        """A viewer arrived: dial again unless refused, locked or outdated."""
        if self.link is not None:
            self.link.nudge()

    def refresh(self, *, force: bool = False) -> None:
        """Ask for the computer's own rows (one request in flight at a time)."""
        link = self.link
        if link is None or not link.is_open:
            return
        if not force and any(route.viewer is None for route in self.routes):
            return
        if link.send(_LIST_SESSIONS):
            self.routes.append(Route(None))

    def refresh_feed(self) -> None:
        """Ask for the computer's Code feed (one request in flight at a time)."""
        link = self.link
        if link is None or not link.is_open or self._feed_asked:
            return
        ask: dict[str, Any] = {"type": _GET_CODE_FEED_TYPE}
        if self.feed_held is not None and self.feed_held.rev:
            # Only what changed since the copy held (TD-5442). An older computer ignores it.
            ask["since"] = self.feed_held.rev
        self._feed_asked = link.send(json.dumps(ask))

    def debounce_refresh(self) -> None:
        if self._refresh is not None:
            return

        def fire() -> None:
            self._refresh = None
            self.refresh()

        self._refresh = asyncio.get_running_loop().call_later(
            self._host.timings.debounce_seconds, fire
        )

    def send_approval(self, viewer: Any, session_id: str, upstream: dict[str, Any]) -> bool:
        """An approval over the control link (no lane open). False when down."""
        link = self.link
        if link is None or not link.is_open or not link.send(json.dumps(upstream)):
            return False
        self.routes.append(Route(viewer, session_id))
        self.refresh(force=True)
        return True

    async def _on_open(self) -> None:
        self.routes.clear()
        self._feed_asked = False
        self.refresh(force=True)
        self.refresh_feed()
        self._host.wake_lanes(self.mch)

    async def _on_frame(self, frame: dict[str, Any]) -> None:
        kind = frame.get("type")
        if kind == "session_list":
            # Answers run in send order on one socket: pop through our marker.
            while self.routes:
                if self.routes.popleft().viewer is None:
                    break
            out = rewrite_from_remote(frame, self.mch, self.name)
            if out is not None:
                self._host.set_rows(self, out.get("sessions") or [], None)
            return
        if kind == "code_feed":
            self._feed_asked = False
            # Validating and scrubbing a large feed runs off the loop (review 2).
            # The count the frames are scrubbed under, read before the scrub: a secret
            # registered during it shows as a change at the next answer (review N1).
            secrets_now = known_secrets_count()
            taken = await asyncio.to_thread(self._take_feed, frame, self.feed_held)
            if taken is None:
                return
            whole, payload, delta = taken
            if whole is None:
                # A delta from a version this hub doesn't hold: ask for the whole feed.
                self.feed_held = None
                self.refresh_feed()
                return
            self.feed_held = whole if whole.rev else None
            if secrets_now != self._feed_secrets:
                # A secret was registered since viewers got their copy: their unchanged cards
                # were scrubbed without it, so everyone gets the whole feed scrubbed again.
                delta = None
                self._feed_secrets = secrets_now
            # Every answer is stamped and scrubbed again (a new name, a new secret), and
            # set_feed skips a frame identical to the last one.
            self._host.set_feed(self, payload, delta)
            return
        if kind != "error":
            return
        if frame.get("in_reply_to") == _GET_CODE_FEED_TYPE:
            self._feed_asked = False
            if frame.get("code") == "unknown_message":
                # Its TST Desk predates the Code feed: say so, not an empty feed.
                self._host.set_feed(self, self._stamp(CodeFeed(unsupported=True)))
            else:
                # Any other refusal: keep the last feed; the next tick asks again.
                log.warning("code feed request refused: %s", frame.get("code"))
            return
        head = self.routes.popleft() if self.routes else None
        if head is None or head.viewer is None:
            log.info(
                "a paired computer refused a refresh",
                extra={"extra_fields": {"machine": self.mch, "code": frame.get("code")}},
            )
            return
        out = rewrite_from_remote(frame, self.mch, self.name)
        if out is None:
            return
        if out.get("session_id") is None and head.session_id is not None:
            out["session_id"] = head.session_id
        await self._host.deliver(head.viewer, scrub_wire_json(json.dumps(out)))

    def _take_feed(
        self, frame: dict[str, Any], held: CodeFeed | None
    ) -> tuple[CodeFeed | None, str, str | None] | None:
        """(whole feed, its frame for viewers, a delta frame for viewers that apply them), or None
        when the frame can't be read; whole None when it is a delta from a version not held.
        Blocking."""
        try:
            feed = CodeFeed.model_validate(frame)
        except ValidationError:
            log.info(
                "a paired computer sent a code feed this build cannot read",
                extra={"extra_fields": {"machine": self.mch}},
            )
            return None
        # Even an older build's absolute path stays on that computer (review 4).
        feed = feed.model_copy(update={"folder": ""})
        if feed.base is not None:
            if held is None:
                return None, "", None
            try:
                whole = apply_delta(held, feed)
            except DeltaGap:
                return None, "", None
            delta: CodeFeed | None = feed
        else:
            whole = feed
            delta = make_delta(held, whole) if held is not None and held.rev and whole.rev else None
        return whole, self._stamp(whole), self._stamp(delta) if delta is not None else None

    def _stamp(self, feed: CodeFeed) -> str:
        """The feed as this hub's viewers see it: under the computer's name."""
        update = {"machine": self.mch, "machine_name": self.name, "seq": 1}
        return scrub_wire_json(feed.model_copy(update=update).model_dump_json())
