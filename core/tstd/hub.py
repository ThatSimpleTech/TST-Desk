"""The daemon's side of TD-5015: peer policy, machine verbs, merged lists.

The daemon keeps one :class:`Hub`. It owns ``computers.yaml`` and the
:class:`~tstd.bridge.Bridge`, and it sits at the daemon's two message
chokepoints:

- :meth:`Hub.intercept` runs after parsing and before dispatch. It
  refuses what a peer may not send (``peer_policy``), answers the four
  machine verbs, and hands a viewer's bridged-id verb to the bridge. It
  never awaits the network (pairing runs as a task).
- :meth:`Hub.finish` runs on every direct reply. A viewer's
  ``session_list`` gains every paired computer's cached rows, and a
  remote peer's ``setup_state`` loses ``remote_devices``,
  ``remote_bind`` and ``remote_port``.

This module never dials; the bridge's links do.
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Awaitable, Callable, Collection
from pathlib import Path
from typing import Any

from .bridge import Bridge
from .bridge_machine import DEFAULT_TIMINGS, Timings
from .bridge_wire import is_bridged
from .logging import get_logger
from .machine_pairing import DEFAULT_POLICY, DialPolicy
from .machines import MachineRegistry
from .peer_policy import MACHINE_VERBS, check, message_session_id
from .protocol import (
    AddMachine,
    ClientMessage,
    ListMachines,
    ReconnectMachine,
    RemoveMachine,
    build_error,
    scrub_wire_json,
)
from .ws import WebSocketServer

log = get_logger("tstd.hub")

# What a remote peer's setup_state leaves out (A.11): this computer's own
# paired devices and its Tailscale address are for its own window only.
REMOTE_SETUP_STATE_DROPS = ("remote_devices", "remote_bind", "remote_port")
# TD-5441: whether the device reading it holds full trust. Set per
# connection in Hub.finish; a broadcast meant for every phone leaves it out.
OWN_TRUST_FIELD = "this_device_full_trust"

_TYPE_RE = re.compile(r'^\{\s*"type"\s*:\s*"([a-z_]+)"')

# intercept() said nothing: the daemon dispatches the message itself.
NOT_HANDLED = object()


def frame_type(payload: str) -> str | None:
    """The ``type`` of a serialized frame whose first key is ``type``."""
    match = _TYPE_RE.match(payload)
    return match.group(1) if match else None


def scrub_setup_state(payload: str, full_trust: bool | None = None) -> str:
    """*payload* as a remote peer may see it.

    *full_trust* is that peer's own device's (TD-5441); None, for a frame
    sent to every phone at once, leaves the field out so no phone reads
    another's.
    """
    data = json.loads(payload)
    for key in REMOTE_SETUP_STATE_DROPS:
        data.pop(key, None)
    data.pop(OWN_TRUST_FIELD, None)
    if full_trust is not None:
        data[OWN_TRUST_FIELD] = full_trust
    return json.dumps(data, ensure_ascii=False)


def merge_session_list(payload: str, extra: list[dict[str, Any]]) -> str:
    """One ``session_list`` with *extra* rows after this computer's own."""
    if not extra:
        return payload
    data = json.loads(payload)
    own = data.get("sessions")
    data["sessions"] = (own if isinstance(own, list) else []) + extra
    return json.dumps(data, ensure_ascii=False)


class Hub:
    """Paired computers for one daemon."""

    def __init__(
        self,
        data_dir: Path,
        ws_server: WebSocketServer,
        own_session_list: Callable[[], Awaitable[str]],
        *,
        policy: DialPolicy | None = None,
        timings: Timings = DEFAULT_TIMINGS,
        phone_grants: Callable[[], Collection[str]] | None = None,
        phone_never: Callable[[ClientMessage], str | None] | None = None,
        full_trust: Callable[[str], bool] | None = None,
    ) -> None:
        self._ws = ws_server
        # TD-5441: whether a paired device holds full trust right now, by its
        # id. Asked on every message, so a revoke applies to the next one.
        # Without a source no device holds it.
        self._full_trust = full_trust
        # TD-5279: the phone permissions switched on right now. Without a
        # source there are none, so every opt-in verb is refused.
        self._phone_grants = phone_grants
        # TD-5301: what no grant opens to a phone, read against the live
        # config. Asked first, so the answer does not depend on a grant.
        self._phone_never = phone_never
        self._own_session_list = own_session_list
        self.registry = MachineRegistry(data_dir)
        self.registry.load()
        self.bridge = Bridge(
            self.registry,
            machine_id=lambda: ws_server.machine_id,
            deliver=self._send,
            on_rows=self._on_rows,
            on_machines=self._on_machines,
            policy=policy if policy is not None else DEFAULT_POLICY,
            timings=timings,
            wants_history=lambda connection: ws_server.peer_view(connection).history,
            wants_replay_done=lambda connection: ws_server.peer_view(connection).replay_done,
            wants_feed_delta=lambda connection: ws_server.peer_view(connection).feed_delta,
        )

    # ── connection lifecycle (ws callbacks) ───────────────────────────

    async def on_handshake(self, connection: Any) -> None:
        """A viewer gets the computer list and starts the control links."""
        peer = self._ws.peer_view(connection)
        if not peer.viewer:
            return
        self.bridge.viewer_connected(connection)
        await self._send(connection, self.bridge.machine_list(include_address=peer.loopback))

    async def on_closed(self, connection: Any) -> None:
        await self.bridge.viewer_closed(connection)

    async def stop(self) -> None:
        await self.bridge.stop()

    # ── the two chokepoints ───────────────────────────────────────────

    def holds_full_trust(self, connection: Any) -> bool:
        """Whether *connection* is a paired phone-kind device with full trust (TD-5441)."""
        if self._full_trust is None or not self._ws.peer_view(connection).phone:
            return False
        device_id = self._ws.device_of(connection)
        return device_id is not None and self._full_trust(device_id)

    def _ordinary_refusal(
        self, msg: ClientMessage, connection: Any, *, bridged: bool, grants: Collection[str]
    ) -> str | None:
        """What a paired phone without full trust would be told, or None."""
        peer = self._ws.peer_view(connection)
        sid = message_session_id(msg)
        if peer.remote and not peer.machine and self._phone_never is not None:
            never = self._phone_never(msg)
            if never is not None:
                return build_error("loopback_only", never, session_id=sid, in_reply_to=msg.type)
        return check(msg, peer, bridged=bridged, grants=grants)

    def may_send(self, msg: ClientMessage, connection: Any) -> bool:
        """Whether *msg* would be let through from *connection*, asked without sending it."""
        grants = self._phone_grants() if self._phone_grants is not None else ()
        if self.holds_full_trust(connection):
            peer = self._ws.peer_view(connection)
            return check(msg, peer, bridged=False, grants=grants, full_trust=True) is None
        return self._ordinary_refusal(msg, connection, bridged=False, grants=grants) is None

    async def intercept(self, msg: ClientMessage, connection: Any) -> object:
        """A reply (str or None) when the hub handles *msg*, else NOT_HANDLED."""
        peer = self._ws.peer_view(connection)
        sid = message_session_id(msg)
        bridged = sid is not None and is_bridged(sid)
        grants = self._phone_grants() if self._phone_grants is not None else ()
        if self.holds_full_trust(connection):
            refusal = check(msg, peer, bridged=bridged, grants=grants, full_trust=True)
            if refusal is not None:
                return refusal
            self._log_full_trust_use(msg, connection, bridged=bridged, grants=grants)
        else:
            refusal = self._ordinary_refusal(msg, connection, bridged=bridged, grants=grants)
            if refusal is not None:
                return refusal
        if msg.type in MACHINE_VERBS:
            return await self._machine_verb(msg, connection, include_address=peer.loopback)
        if bridged and peer.viewer:
            return self.bridge.forward(connection, msg.model_dump(mode="json"))
        return NOT_HANDLED

    def _log_full_trust_use(
        self, msg: ClientMessage, connection: Any, *, bridged: bool, grants: Collection[str]
    ) -> None:
        """The daemon log's line when full trust let through what a phone is refused."""
        if self._ordinary_refusal(msg, connection, bridged=bridged, grants=grants) is None:
            return
        log.warning(
            "full-trust device sent what a phone is refused",
            extra={"extra_fields": {"device_id": self._ws.device_of(connection), "verb": msg.type}},
        )

    def finish(self, reply: str, connection: Any) -> str:
        """Merge a viewer's session_list; scrub a remote peer's setup_state."""
        kind = frame_type(reply)
        if kind not in ("session_list", "setup_state"):
            return reply
        peer = self._ws.peer_view(connection)
        if kind == "session_list" and peer.viewer:
            return merge_session_list(reply, self.bridge.cached_rows())
        if kind == "setup_state" and peer.remote:
            return scrub_setup_state(reply, self.holds_full_trust(connection))
        return reply

    # ── machine verbs ─────────────────────────────────────────────────

    async def _machine_verb(
        self, msg: ClientMessage, connection: Any, *, include_address: bool
    ) -> str | None:
        if isinstance(msg, AddMachine):
            # Checked again here: pairing a computer hands out access, so only
            # this computer's own window or CLI does it, full trust or not (TD-5441).
            if not self._ws.peer_view(connection).loopback:
                return build_error(
                    "loopback_only",
                    "Only the computer itself can add or remove computers.",
                    in_reply_to=msg.type,
                )
            return self.bridge.start_add(
                connection, link=msg.link, host=msg.host, port=msg.port, code=msg.code
            )
        error: str | None = None
        if isinstance(msg, RemoveMachine):
            error = await self.bridge.remove(msg.machine)
        elif isinstance(msg, ReconnectMachine):
            error = self.bridge.reconnect(msg.machine)
        elif not isinstance(msg, ListMachines):
            return None
        return error or self.bridge.machine_list(include_address=include_address)

    # ── bridge callbacks ──────────────────────────────────────────────

    async def _send(self, connection: Any, payload: str) -> None:
        with contextlib.suppress(Exception):
            await self._ws.push(connection, payload)  # after any reply in hand (TD-5446)

    async def _merged_list(self, own: str | None = None) -> tuple[str, str] | None:
        """Every computer's rows as one list, before and after its scrub.

        *own* is this computer's part when the caller has it already.
        """
        try:
            listing = own if own is not None else await self._own_session_list()
            merged = merge_session_list(listing, self.bridge.cached_rows())
            return merged, scrub_wire_json(merged)
        except Exception:
            log.exception("could not build the merged session list")
            return None

    async def _on_rows(self, changed: bool, requester: Any) -> None:
        listed = await self._merged_list()
        if listed is None:
            return
        targets = self._ws.viewer_connections() if changed else []
        if requester is not None and requester not in targets:
            targets.append(requester)
        # Every viewer at once (TD-5452): one that stopped reading never holds
        # up the next.
        await self._deliver([(connection, listed[1]) for connection in targets])

    async def push_rows(
        self, exclude: Any = None, own: str | None = None
    ) -> tuple[str, str] | None:
        """Send every viewer the fresh list: a row changed that it cannot know of (TD-5523).

        Not *exclude*: the one that changed it, whose reply says it (TD-5568).
        *own* is that reply's list, so that it is not built a second time.
        Returns what was sent, before and after its scrub (TD-5569).
        """
        if all(connection is exclude for connection in self._ws.viewer_connections()):
            return None
        listed = await self._merged_list(own)
        if listed is not None:
            viewers = self._ws.viewer_connections()
            await self._deliver([(c, listed[1]) for c in viewers if c is not exclude])
        return listed

    async def _on_machines(self) -> None:
        frames = []
        for connection in self._ws.viewer_connections():
            peer = self._ws.peer_view(connection)
            frames.append((connection, self.bridge.machine_list(include_address=peer.loopback)))
        await self._deliver(frames)

    async def _deliver(self, frames: list[tuple[Any, str]]) -> None:
        with contextlib.suppress(Exception):
            await self._ws.deliver(frames)
