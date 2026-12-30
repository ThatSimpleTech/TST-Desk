"""Local WebSocket server for the TST Desk daemon.

Binds 127.0.0.1 by default, writes a port file with a random auth token,
and supports multiple simultaneous client connections. An opt-in
``remote.bind`` may add a Tailscale address on the same port — never
``0.0.0.0`` / ``::``. The port file still describes loopback.

A hello on the extra listener (or any non-loopback peer) must present
the rotating token in ``{user_data_dir}/remote-token``. The port-file
token is not enough there. Loopback hellos keep using ``hello.token``
against the port-file token — one field, two expected values.

A paired device (TD-5014) presents its own key there instead. A remote
peer pairs by sending ``pair`` as its first frame: the one-time code is
spent, the device is minted a key in ``pair_ok``, and the socket closes.
A ``pair`` carrying ``replaces`` (the phone's old key) also retires the
device that key belongs to. Codes and keys are never logged.

While the paired devices file cannot be read, a remote hello that is not
the legacy token gets ``devices_unavailable`` (keep the key, retry), and
each one retries the read. A device connecting or dropping calls
``on_device_presence`` so the computer's windows can refresh the list.

Post-handshake messages are routed to a message handler provided by the
daemon. The handler receives parsed messages and returns responses to
send back to the client.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any, Literal
from weakref import WeakSet

import websockets.exceptions
from websockets.asyncio.server import Server, ServerConnection, serve

from . import __version__
from .attachments import WS_MAX_FRAME_BYTES
from .data_version import read_only
from .identity import load_or_mint_machine_id
from .in_time import in_time
from .logging import get_logger
from .net_log import host_class
from .peer_policy import ALERTS_FEATURE, LOOPBACK_PLAIN, PeerView, classify
from .port_file import PORT_FILE_NAME as _PORT_FILE
from .port_file import release_port_file, write_port_file
from .protocol import (
    HandshakeError,
    RemoteDeviceSummary,
    build_error,
    build_hello_ack,
    build_pair_ok,
    build_ping,
    handshake_type,
    parse_hello,
    parse_pair,
    validate_hello,
    validate_token,
    validate_version,
)
from .remote_auth import (
    REMOTE_TOKEN_FILE,
    connection_is_remote,
    is_loopback_host,
    read_remote_token_file,
    remove_remote_token_file,
    write_remote_token_file,
)
from .remote_devices import (
    DEVICES_UNAVAILABLE_MESSAGE,
    PAIR_FAILED_MESSAGE,
    PAIR_LOCKED_MESSAGE,
    DeviceKind,
    DeviceLimitError,
    PairingCodes,
    RemoteDeviceRegistry,
    desktop_name,
)
from .store_recovery import keep_damaged
from .tailscale_bind import InterfaceEnumerator, resolve_remote_bind

log = get_logger("tstd.ws")


class _Place:
    """One frame's place in its connection's send line (TD-5446)."""

    __slots__ = ("counted", "held", "ready", "sent", "size", "turn")

    def __init__(self, ready: bool, size: int = 0, held: bool = False) -> None:
        self.ready = ready  # a reply is ready once scrubbed; a push at once
        self.sent = False
        self.size = size  # the frame's length in characters, 0 for a reply
        # In its connection's backlog until its send has drained, or until it
        # leaves the line when the caller sends it itself (TD-5455).
        self.held = held
        self.counted = True
        self.turn: asyncio.Future[None] = asyncio.get_running_loop().create_future()


# Who a broadcast reaches (TD-5015). Machine peers never get one.
Audience = Literal["all", "viewers", "loopback"]

# Token length in bytes (64 hex chars)
_TOKEN_BYTES = 32

# How often the server emits the application-level ping (TD-1716).  Fast
# enough that a client can call a 30s silence a zombie after two missed
# frames; slow enough to cost nothing.
PING_INTERVAL_SECONDS = 15.0

# A phone's alert connection (TD-5599) gets no application ping, and the
# library's own at this pace: often enough that a router keeps the line open,
# seldom enough for a phone that lies asleep. A phone that answers slowly is
# waited for as long, so it is not cut off for being asleep.
ALERT_PING_SECONDS = 240.0

# Host grace is 5s. The library's close handshake defaults to 10s, so
# one peer that never acks used to be killed with the port file still
# on disk. One second fits two clients inside that grace.
_SHUTDOWN_CLOSE_SECONDS = 1.0

# A broadcast or delivery returns once every connection has its place in
# line; the frames go out behind it (TD-5455). Nothing then slows a
# producer down to its slowest reader, so a connection whose line grows past
# either of these is closed instead: its client reconnects and reads its
# state again. Measured on a busy computer (a session streaming, the Code
# feed changing every poll): a window and phones on links from 20 down to
# 0.3 Mbit/s never had more than 2 frames (103,664 characters) waiting, and
# a phone whose link went silent at most 6 (505,565) before the keepalive
# dropped it. A frame waits from its place in line until its send drains.
# The characters allow four Code feed frames at their 4 MiB cap.
MAX_QUEUED_FRAMES = 256
MAX_QUEUED_CHARS = 16 * 1024 * 1024
QUEUE_FULL_CLOSE_CODE = 1013  # "try again later"
QUEUE_FULL_CLOSE_REASON = "too far behind"


def generate_token() -> str:
    """Generate a random hex auth token."""
    return secrets.token_hex(_TOKEN_BYTES)


def _is_token(value: str) -> bool:
    """True for a token this module could have minted (64 hex chars)."""
    if len(value) != 2 * _TOKEN_BYTES:
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return True


async def _close_client(
    conn: ServerConnection, code: int = 1001, reason: str = "Server shutting down"
) -> None:
    """Close one client without waiting out a peer that never acks.

    The library's close first waits for the write buffer to drain, with no
    limit, and only then starts its close timeout: a reader that stopped
    reading kept it waiting for good (TD-5455 review). Past the same second,
    the connection is dropped.
    """
    conn.close_timeout = _SHUTDOWN_CLOSE_SECONDS
    with contextlib.suppress(
        websockets.exceptions.ConnectionClosed,
        websockets.exceptions.ConcurrencyError,
        OSError,
    ):
        try:
            await in_time(conn.close(code, reason), _SHUTDOWN_CLOSE_SECONDS)
        except TimeoutError:
            transport = getattr(conn, "transport", None)
            if transport is not None:
                transport.abort()


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_UNSPECIFIED_HOSTS = frozenset({"0.0.0.0", "::", "", "*"})


def validate_interface(host: str, *, extra_allowed: str | None = None) -> None:
    """Assert that *host* is a legal bind target.

    Loopback is always allowed. ``0.0.0.0`` and ``::`` are never allowed.
    A non-loopback host is allowed only when it is exactly *extra_allowed*
    — the address ``resolve_remote_bind`` already classified as Tailscale.
    Default callers (no extra) stay loopback-only.

    Raises:
        ValueError: If host is not a permitted bind address.
    """
    if host in _UNSPECIFIED_HOSTS:
        raise ValueError(
            f"Refusing to bind to {host!r}: prime directive §2.1 requires "
            f"loopback only (127.0.0.1, ::1, or localhost). "
            f"This is enforced by the server, not by convention."
        )
    if host in _LOOPBACK_HOSTS:
        return
    if (
        extra_allowed is not None
        and extra_allowed not in _UNSPECIFIED_HOSTS
        and host == extra_allowed
    ):
        return
    raise ValueError(
        f"Refusing to bind to {host!r}: prime directive §2.1 requires "
        f"loopback only (127.0.0.1, ::1, or localhost). "
        f"This is enforced by the server, not by convention."
    )


class WebSocketServer:
    """Async WebSocket server bound to loopback, plus optional Tailscale.

    Usage:
        server = WebSocketServer(data_dir=...)
        await server.start()
        # ... server is running, clients connect ...
        await server.stop()
    """

    def __init__(
        self,
        data_dir: Path,
        handshake_timeout: float = 10.0,
        message_handler: Callable[[str, ServerConnection], Awaitable[str | None]] | None = None,
        on_disconnect: Callable[[ServerConnection], Awaitable[None]] | None = None,
        ping_interval: float | None = None,
        bind: str = "",
        interfaces: InterfaceEnumerator | None = None,
        is_remote_connection: Callable[[ServerConnection], bool] | None = None,
        port: int = 0,
        devices: RemoteDeviceRegistry | None = None,
        pairing: PairingCodes | None = None,
        on_paired: Callable[[RemoteDeviceSummary], Awaitable[None]] | None = None,
        on_device_presence: Callable[[str], Awaitable[None]] | None = None,
        on_handshake: Callable[[ServerConnection], Awaitable[None]] | None = None,
        machine_id: str | None = None,
    ) -> None:
        self.data_dir = data_dir
        #: The port file says that this engine outlives its app (TD-5603).
        self.outlive = False
        # 0 is a random port. A fixed one keeps a saved phone working
        # across restarts (TD-5005); if it is taken, start() falls back.
        self._preferred_port = port
        self._server: Server | None = None
        self._extra_server: Server | None = None
        self._token: str = ""
        self._remote_token: str = ""
        self._port: int = 0
        self._connections: set[ServerConnection] = set()
        # Those whose key counts no more. A closing connection is still read for up to a
        # second, and what comes in then is nobody's.
        self._cut: WeakSet[ServerConnection] = WeakSet()
        # Connections past the handshake — the only ones a ping is meaningful
        # to, and the only ones that ever receive one.
        self._handshaken: set[ServerConnection] = set()
        # Each connection's line of frames waiting to be sent (TD-5446). A
        # line exists only while a frame waits: it is dropped when it empties
        # and on disconnect. A plain dict, not a weak one: a caller's
        # connection may be any object, such as a bare object().
        self._send_lines: dict[Any, deque[_Place]] = {}
        # Each connection's backlog (TD-5455): [frames, characters] from the
        # moment a frame takes its place until its send has drained. A frame
        # leaves the line when its write starts; until the drain ends it sits
        # in the connection's write buffer, so the line alone is not the backlog.
        self._backlog: dict[Any, list[int]] = {}
        # Sends a broadcast or delivery left running, and the connections
        # being closed for falling too far behind (TD-5455).
        self._sending: set[asyncio.Future[Any]] = set()
        self._closing_behind: set[Any] = set()
        self._handshake_timeout = handshake_timeout
        self._message_handler = message_handler
        self._on_disconnect = on_disconnect
        # Resolved at init so a test can quiet the cadence by patching
        # PING_INTERVAL_SECONDS without restating every constructor (TD-1716).
        self._ping_interval = PING_INTERVAL_SECONDS if ping_interval is None else ping_interval
        self._ping_task: asyncio.Task[None] | None = None
        self._bind = bind
        self._interfaces = interfaces
        self._extra_host: str | None = None
        self._is_remote_connection = is_remote_connection
        # TD-5014: the daemon passes the registry it loaded; a bare server
        # (tests) reads the same file itself.
        if devices is None:
            devices = RemoteDeviceRegistry(data_dir)
            devices.load()
        self._devices = devices
        self._pairing = pairing if pairing is not None else PairingCodes()
        self._on_paired = on_paired
        self._on_device_presence = on_device_presence
        # Handshaken connections that presented a device key, by device id.
        self._device_of: dict[ServerConnection, str] = {}
        # The kind its device record had when it authenticated (TD-5421,
        # review round 2): what an approver is, never a hello feature.
        self._device_kind: dict[ServerConnection, DeviceKind] = {}
        # Set by stop(): the closes it causes are not presence worth telling.
        self._stopping = False
        # TD-5015: what each handshaken connection is (viewer, machine peer).
        self._peers: dict[ServerConnection, PeerView] = {}
        self._on_handshake = on_handshake
        self._machine_id = machine_id

    @property
    def port(self) -> int:
        return self._port

    @property
    def preferred_port(self) -> int:
        """The port start() tried first; 0 when it went straight to a random one."""
        return self._preferred_port

    @property
    def token(self) -> str:
        return self._token

    @property
    def remote_token(self) -> str:
        return self._remote_token

    @property
    def extra_host(self) -> str | None:
        return self._extra_host

    @property
    def devices(self) -> RemoteDeviceRegistry:
        return self._devices

    @property
    def pairing(self) -> PairingCodes:
        return self._pairing

    @property
    def machine_id(self) -> str | None:
        """This computer's identity (``mid_``), minted at start()."""
        return self._machine_id

    def peer_view(self, websocket: ServerConnection) -> PeerView:
        """What this connection is. One not handshaken here: plain loopback."""
        return self._peers.get(websocket, LOOPBACK_PLAIN)

    def viewer_connections(self) -> list[ServerConnection]:
        return [conn for conn, peer in self._peers.items() if peer.viewer]

    def used_here(self) -> bool:
        """Someone on this computer is connected: the app, or a ``tst`` command."""
        return any(
            not (peer.remote or peer.machine or peer.alerts) for peer in self._peers.values()
        )

    def everyone_elsewhere(self) -> bool:
        """Someone is connected, and every connection is a phone or another computer.

        A phone's alert connection is nobody: the phone lies somewhere (TD-5599).
        """
        peers = [peer for peer in self._peers.values() if not peer.alerts]
        return bool(peers) and all(peer.remote or peer.machine for peer in peers)

    def connected_device_ids(self) -> set[str]:
        """Paired devices with at least one live, handshaken connection.

        One for alerts alone does not count (TD-5599): it says that the phone
        can be reached, not that somebody uses it.
        """
        return {dev for conn, dev in self._device_of.items() if not self.peer_view(conn).alerts}

    def device_of(self, websocket: ServerConnection) -> str | None:
        """The paired device this connection authenticated as, if any."""
        return self._device_of.get(websocket)

    def connections_of(self, device_id: str) -> list[ServerConnection]:
        """Every live connection of one paired device, on either listener, but its alerts'."""
        return [
            conn
            for conn, dev in self._device_of.items()
            if dev == device_id and not self.peer_view(conn).alerts
        ]

    # ── frame order per connection (TD-5446) ─────────────────────────
    #
    # A frame is written to the socket when its send() starts, before the
    # send yields to drain, so frames reach a client in the order their
    # sends start. A reply scrubbed off the loop would break that: a push
    # made during the scrub would start first. So each sender takes a place
    # in its connection's line when its frame is built, and sends only from
    # the head. Nothing is held across a send: a slow reader's drain never
    # holds up another frame. With no line, a sender takes and leaves its
    # place without yielding, as before.

    def _take_place(
        self, websocket: Any, *, ready: bool = True, size: int = 0, held: bool = False
    ) -> _Place:
        line = self._send_lines.get(websocket)
        if line is None:
            line = self._send_lines[websocket] = deque()
        place = _Place(ready, size, held)
        line.append(place)
        backlog = self._backlog.setdefault(websocket, [0, 0])
        backlog[0] += 1
        backlog[1] += size
        self._wake_head(websocket)
        if backlog[0] > MAX_QUEUED_FRAMES or backlog[1] > MAX_QUEUED_CHARS:
            self._close_behind(websocket, backlog[0], backlog[1])
        return place

    def _settle(self, websocket: Any, place: _Place) -> None:
        """Take a frame out of its connection's backlog, once (TD-5455)."""
        if not place.counted:
            return
        place.counted = False
        backlog = self._backlog.get(websocket)
        if backlog is None:
            return
        backlog[0] -= 1
        backlog[1] -= place.size
        if backlog[0] <= 0:
            del self._backlog[websocket]

    def _close_behind(self, websocket: Any, frames: int, chars: int) -> None:
        """Close a connection whose line passed the limit (TD-5455), once.

        Its frames waiting in line then find it closed and are dropped; its
        client reconnects and reads its state again.
        """
        if websocket in self._closing_behind:
            return
        self._closing_behind.add(websocket)
        log.warning(
            "closing a connection too far behind",
            extra={"extra_fields": {"frames_waiting": frames, "chars_waiting": chars}},
        )

        async def close() -> None:
            try:
                await _close_client(websocket, QUEUE_FULL_CLOSE_CODE, QUEUE_FULL_CLOSE_REASON)
            except Exception:
                log.exception("could not close a connection too far behind")
            finally:
                self._closing_behind.discard(websocket)

        self._track(asyncio.ensure_future(close()))

    def _track(self, task: asyncio.Future[Any]) -> None:
        self._sending.add(task)
        task.add_done_callback(self._sending.discard)

    def _wake_head(self, websocket: Any) -> None:
        line = self._send_lines.get(websocket)
        if line and line[0].ready and not line[0].turn.done():
            line[0].turn.set_result(None)

    def _leave(self, websocket: Any, place: _Place) -> None:
        line = self._send_lines.get(websocket)
        if line is None:
            return
        try:
            line.remove(place)
        except ValueError:
            return
        if not place.held:
            self._settle(websocket, place)
        if line:
            self._wake_head(websocket)
        else:
            del self._send_lines[websocket]

    async def _await_turn(self, websocket: Any, place: _Place) -> None:
        """Wait to reach the head of the line, then leave it; the caller sends at once.

        The next sender is woken here, but runs only after the caller's
        send has written its frame and yielded.
        """
        try:
            await place.turn
        finally:
            self._leave(websocket, place)

    @contextlib.asynccontextmanager
    async def replying(self, websocket: Any) -> AsyncIterator[None]:
        """A reply's place in its connection's line, taken before it is scrubbed.

        On a clean exit the reply waits for its turn: after frames that were
        waiting before it, ahead of every frame pushed during the scrub.
        The caller must send the reply without yielding in between.
        """
        place = self._take_place(websocket, ready=False)
        try:
            yield
        except BaseException:
            self._leave(websocket, place)
            raise
        place.ready = True
        self._wake_head(websocket)
        await self._await_turn(websocket, place)

    async def push(self, websocket: Any, frame: str) -> None:
        """A frame this server pushes: in line behind any reply being scrubbed."""
        place = self._take_place(websocket, size=len(frame), held=True)
        try:
            await self._await_turn(websocket, place)
            await websocket.send(frame)
        finally:
            self._settle(websocket, place)

    async def send_to(self, websocket: ServerConnection, payload: str) -> bool:
        """One frame to one connection; False when it closed meanwhile."""
        try:
            await self.push(websocket, payload)
        except (websockets.exceptions.ConnectionClosed, OSError, RuntimeError):
            return False
        return True

    async def send_to_device(
        self, device_id: str, frame_for: Callable[[ServerConnection], str]
    ) -> int:
        """Send each live connection of one device its own frame (TD-5441).

        A connection that closed meanwhile is skipped. Returns how many got a
        place in line; the sends finish on their own (TD-5455).
        """
        return await self.deliver(
            (conn, frame_for(conn)) for conn in self.connections_of(device_id)
        )

    async def deliver(self, frames: Iterable[tuple[Any, str]]) -> int:
        """Give each connection its own frame; return once each has its place (TD-5455).

        Every place is taken in one pass before any send, as a broadcast's
        are, and each connection is sent to in its own task (TD-5452). The
        call no longer waits for those sends: a producer that delivers twice
        in a row never waits out a slow reader in between. A connection being
        closed for falling behind is skipped. Returns how many got a place.
        """
        # Every frame first: a frame that can't be built leaves no place
        # behind to hold up that connection's later frames.
        built = [(conn, frame) for conn, frame in frames if conn not in self._closing_behind]
        return await self._send_all(
            [
                (conn, self._take_place(conn, size=len(frame), held=True), frame)
                for conn, frame in built
            ]
        )

    async def _send_all(self, places: list[tuple[Any, _Place, str]]) -> int:
        """Send each frame from its place in its own task, left running (TD-5455).

        Frames still reach each connection in the order their places were
        taken: each task sends only from the head of its line. A connection
        that closed meanwhile is skipped. Before returning, the call yields
        once: the tasks run first, and each one whose turn has come writes its
        frame then (a write happens when a send starts, before its drain), as
        main's in-call sends did. Only the drains are left running.
        """

        async def send_one(conn: Any, place: _Place, frame: str) -> bool:
            place.sent = True
            try:
                await self._await_turn(conn, place)
                await conn.send(frame)
            except (websockets.exceptions.ConnectionClosed, OSError, RuntimeError):
                return False
            except Exception:
                log.exception("send failed")
                return False
            finally:
                self._settle(conn, place)
            return True

        def unstarted_leaves(conn: Any, place: _Place) -> Callable[[object], None]:
            # A task cancelled before it started never left its place.
            def done(_task: object) -> None:
                if not place.sent:
                    self._leave(conn, place)
                    self._settle(conn, place)

            return done

        for conn, place, frame in places:
            task = asyncio.ensure_future(send_one(conn, place, frame))
            self._track(task)
            task.add_done_callback(unstarted_leaves(conn, place))
        if places:
            await asyncio.sleep(0)  # the tasks made above run before this resumes
        return len(places)

    def device_kind_of(self, websocket: ServerConnection) -> DeviceKind | None:
        """The kind of the device record this connection authenticated with, if any.

        None for the loopback and legacy remote tokens, which are no device.
        Read from the registry at the handshake, never from hello features.
        """
        return self._device_kind.get(websocket)

    def cut_off(self, device_id: str) -> list[ServerConnection]:
        """Its connections, on which nothing counts from now on. :meth:`close_device` ends them."""
        conns = [conn for conn, dev in self._device_of.items() if dev == device_id]
        self._cut.update(conns)
        return conns

    async def close_device(self, device_id: str) -> int:
        """Close every connection of one device (TD-5014). Returns how many."""
        conns = self.cut_off(device_id)
        # Untracked now, so the next setup_state already reads disconnected.
        for conn in conns:
            self._device_of.pop(conn, None)
            self._device_kind.pop(conn, None)
        if conns:
            await asyncio.gather(*(_close_client(c, 1008, "device removed") for c in conns))
        return len(conns)

    def peer_is_remote(self, websocket: ServerConnection) -> bool:
        """True when this connection is not this computer's own window or CLI.

        After the handshake this is what the handshake decided: a paired
        device's key on the loopback listener is that device (TD-5441), so
        it is remote here too, for as long as the connection lasts. Before
        it, the socket decides.
        """
        peer = self._peers.get(websocket)
        if peer is not None:
            return peer.remote
        return self._socket_is_remote(websocket)

    def _socket_is_remote(self, websocket: ServerConnection) -> bool:
        """The extra (Tailscale) listener or a non-loopback peer: must present a remote key."""
        if self._is_remote_connection is not None:
            return self._is_remote_connection(websocket)
        return connection_is_remote(
            self._extra_host,
            websocket.local_address,
            websocket.remote_address,
        )

    @property
    def bound_hosts(self) -> tuple[str, ...]:
        hosts: list[str] = []
        for server in (self._server, self._extra_server):
            if server is None:
                continue
            for sock in server.sockets:
                hosts.append(sock.getsockname()[0])
        return tuple(hosts)

    async def start(self) -> None:
        """Start the WebSocket server on loopback, and Tailscale if configured."""
        self._stopping = False
        self._token = generate_token()
        if self._machine_id is None:
            self._machine_id = load_or_mint_machine_id(self.data_dir)
        extra = resolve_remote_bind(self._bind, self._interfaces)
        validate_interface("127.0.0.1")
        if extra is not None:
            validate_interface(extra, extra_allowed=extra)

        loopback = await self._serve_loopback()
        self._server = loopback
        self._port = loopback.sockets[0].getsockname()[1]

        if extra is not None:
            try:
                self._extra_server = await self._listen(extra, self._port)
                self._extra_host = extra
            except OSError as e:
                # TD-5568: the network may not be up yet at login. The app
                # starts without the address, as it does when the interface
                # is not there; switching remote attach on tries it again.
                log.warning(
                    "remote attach is on but its address could not be opened",
                    extra={"extra_fields": {"bind": extra, "error": e.strerror or str(e)}},
                )

        write_port_file(self.data_dir, self._port, self._token, outlive=self.outlive)
        # A 127.0.0.1 extra is still loopback — no remote token. Tests may
        # inject is_remote_connection without binding a second host.
        if (
            self._extra_host is not None and not is_loopback_host(self._extra_host)
        ) or self._is_remote_connection is not None:
            self._issue_remote_token()

        if self._ping_interval > 0:
            self._ping_task = asyncio.create_task(self._ping_loop())

        log.info(
            "ws server started",
            extra={"extra_fields": {"port": self._port, "extra_host": self._extra_host}},
        )

    async def apply_bind(self, spec: str) -> None:
        """Rebind the extra Tailscale listener without touching loopback.

        Empty *spec* drops the extra server and the remote-token file.
        A new spec resolves, replaces the extra listener on the same
        port, and mints a remote token when the host is not loopback.
        The loopback server and port file stay put.
        """
        extra = resolve_remote_bind(spec, self._interfaces)
        self._bind = spec.strip()
        if extra == self._extra_host:
            return
        await self._stop_extra(revoke=extra is None)
        if extra is None:
            return
        if self._server is None or self._port == 0:
            raise RuntimeError("cannot apply a remote bind before the loopback server is up")
        validate_interface(extra, extra_allowed=extra)
        self._extra_server = await self._listen(extra, self._port)
        self._extra_host = extra
        if not is_loopback_host(extra) or self._is_remote_connection is not None:
            self._issue_remote_token()
        log.info(
            "ws extra listener updated",
            extra={"extra_fields": {"port": self._port, "extra_host": self._extra_host}},
        )

    async def _stop_extra(self, *, revoke: bool) -> None:
        """Drop the extra listener. Loopback stays.

        *revoke* also deletes the remote-token file: remote attach turned
        off. A shutdown or a host change keeps it (TD-5005).
        """
        extra = self._extra_server
        self._extra_server = None
        self._extra_host = None
        if extra is not None:
            extra.close()
            await extra.wait_closed()
        if revoke:
            remove_remote_token_file(self.data_dir)
        self._remote_token = ""

    async def _ping_loop(self) -> None:
        """Emit an application-level ping to every handshaken client (TD-1716).

        A suspended webview (macOS App Nap on an occluded window) keeps a
        healthy socket while its JavaScript is frozen: the OS answers
        transport-level ping/pong for it, so the transport can never report
        the client dead.  This frame has to be processed by the client's own
        event loop, which makes its absence the one honest signal that the
        client stopped running — the basis of the client's zombie test on
        resume.
        """
        frame = build_ping()
        # Each client is pinged in its own task (TD-5452): sent one after
        # another, a reader that stopped reading held every later client's
        # ping up by its drain, long enough for those clients to call the
        # silence a zombie. A client still draining its last ping is skipped,
        # so pings never pile up behind it.
        pinging: dict[Any, asyncio.Task[None]] = {}
        try:
            while True:
                await asyncio.sleep(self._ping_interval)
                pinging = {conn: task for conn, task in pinging.items() if not task.done()}
                for conn in list(self._handshaken):
                    if conn not in pinging:
                        pinging[conn] = asyncio.create_task(self._ping(conn, frame))
        finally:
            for task in pinging.values():
                task.cancel()

    @staticmethod
    async def _ping(conn: Any, frame: str) -> None:
        try:
            await conn.send(frame)
        except (websockets.exceptions.ConnectionClosed, OSError, RuntimeError):
            pass  # closed meanwhile: it re-reads its state when it reconnects
        except Exception:
            # One client's failed ping never stops the others' (it ended the
            # loop on main).
            log.exception("app ping failed")

    async def broadcast(
        self,
        payload: str,
        *,
        loopback_only: bool = False,
        audience: Audience = "all",
        exclude: object | None = None,
        remote_payload: str | None = None,
    ) -> int:
        """Send one frame to every handshaken client. Returns how many got a place.

        Unlike a session event, which goes to the connections attached to
        that session, this reaches every client that finished the handshake
        — the right shape for state that belongs to the user data dir
        rather than to a session, such as the scheduled-job list.
        *loopback_only* skips remote peers (TD-5014's ``pairing_completed``);
        it is ``audience="loopback"``. ``"viewers"`` reaches viewers only.
        Machine peers never get a broadcast (TD-5015). *exclude* is one
        connection to leave out: the one whose own reply already says it
        (TD-5236). *remote_payload*, with ``audience="loopback"``, is what a
        remote peer gets in place of being skipped: the same state as a
        remote peer is allowed to see it (TD-5242). With ``"viewers"`` it is
        what a remote viewer (a phone) gets in place of *payload* (TD-5440).

        A client that closed between the snapshot and the send is skipped,
        not an error: it will re-read the state when it reconnects. The call
        returns once every client has its place in line, without waiting for
        the sends (TD-5455); a client being closed for falling behind is
        skipped.
        """
        if loopback_only:
            audience = "loopback"
        # Every place is taken in one pass, before any send, so a later
        # broadcast never reaches a connection ahead of this one. Each
        # connection is then sent to in its own task: one that is waiting (a
        # reply being scrubbed) or draining (a reader that stopped reading)
        # never holds up another connection's frames.
        places: list[tuple[ServerConnection, _Place, str]] = []
        for conn in list(self._handshaken):
            if conn is exclude or conn in self._closing_behind:
                continue
            peer = self.peer_view(conn)
            if peer.machine or (audience == "viewers" and not peer.viewer):
                continue
            frame = payload
            if self.peer_is_remote(conn):
                if audience == "loopback" and remote_payload is None:
                    continue
                if remote_payload is not None:
                    frame = remote_payload
            places.append((conn, self._take_place(conn, size=len(frame), held=True), frame))
        return await self._send_all(places)

    async def stop(self) -> None:
        """Stop the WebSocket server and close all connections.

        The port file is released before any await. It used to be
        unlinked only after every client finished its close handshake,
        and a peer that never acked outlived the host's kill grace.
        Releasing again at the end would delete a successor's file.
        The remote token goes with the extra listener.
        """
        log.info("ws server stopping")
        self._stopping = True
        release_port_file(self.data_dir)
        # Same turn as server.close(), before any await: the library's
        # close task reads this when it runs, and the default is 10s.
        # ``connections`` covers a socket that finished the HTTP upgrade
        # but has not reached ``_on_connect`` yet.
        armed = set(self._connections)
        for server in (self._server, self._extra_server):
            # Test doubles stand in for the listener and have no client set.
            if isinstance(server, Server):
                armed.update(server.connections)
        for conn in armed:
            conn.close_timeout = _SHUTDOWN_CLOSE_SECONDS
        # Stop accepting before the close wait so a new handshake cannot
        # attach and hold ``wait_closed`` at the library's 10s default.
        if self._server is not None:
            self._server.close()
        if self._extra_server is not None:
            self._extra_server.close()

        if self._ping_task is not None:
            self._ping_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._ping_task
            self._ping_task = None

        connections = list(self._connections)
        if connections:
            await asyncio.gather(*(_close_client(conn) for conn in connections))
        # Sends a broadcast left running end with their connections (TD-5455).
        pending = list(self._sending)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        # A close task cancelled before it ran never left this set.
        self._closing_behind.clear()
        self._backlog.clear()
        self._connections.clear()
        self._handshaken.clear()
        self._device_of.clear()
        self._device_kind.clear()
        self._peers.clear()

        await self._stop_extra(revoke=False)
        if self._server is not None:
            await self._server.wait_closed()
        self._server = None

        log.info("ws server stopped")

    def _listen(self, host: str, port: int) -> Awaitable[Server]:
        """Open one listener.

        ``max_size`` is the frame an attachment message has to fit in.
        Leaving the library default (1 MiB) drops a multi-megabyte
        screenshot before the daemon can refuse it with copy.
        """
        return serve(
            self._on_connect,
            host,
            port,
            process_request=self._auth_middleware,
            max_size=WS_MAX_FRAME_BYTES,
        )

    async def _serve_loopback(self) -> Server:
        """Bind loopback on the preferred port, or a random one if it is busy."""
        if self._preferred_port:
            try:
                return await self._listen("127.0.0.1", self._preferred_port)
            except OSError:
                log.warning(
                    "preferred port busy; using a random port",
                    extra={"extra_fields": {"port": self._preferred_port}},
                )
        return await self._listen("127.0.0.1", 0)

    def _issue_remote_token(self) -> None:
        """Load the saved remote token, or mint one if there is none.

        The token survives restarts so a saved phone keeps working
        (TD-5005). It changes only on :meth:`rotate_remote_token` or when
        remote attach is turned off, which deletes the file.
        """
        saved = read_remote_token_file(self.data_dir)
        if saved is not None and _is_token(saved) and saved != self._token:
            self._remote_token = saved
            (self.data_dir / REMOTE_TOKEN_FILE).chmod(0o600)
            return
        if saved is None and (self.data_dir / REMOTE_TOKEN_FILE).is_file():
            keep_damaged(self.data_dir / REMOTE_TOKEN_FILE, "phone_key")
        self._mint_remote_token()

    def _mint_remote_token(self) -> None:
        token = generate_token()
        while token == self._token:
            token = generate_token()
        self._remote_token = token
        if read_only() is None:  # UPGRADE-02: a newer version's folder
            write_remote_token_file(self.data_dir, token)

    async def rotate_remote_token(self) -> bool:
        """Replace the remote token and drop its remote clients (TD-5005).

        Returns False when no remote listener is up, so there is no token
        to replace. A phone still holding the old token must be given
        the new one. Paired devices keep their own keys and stay (TD-5014).
        """
        if self._extra_host is None or not self._remote_token:
            return False
        self._mint_remote_token()
        remote = [
            c for c in self._connections if self.peer_is_remote(c) and c not in self._device_of
        ]
        self._cut.update(remote)
        if remote:
            await asyncio.gather(*(_close_client(conn) for conn in remote))
        log.info("remote token rotated", extra={"extra_fields": {"dropped": len(remote)}})
        return True

    async def _answer(self, raw: str, websocket: ServerConnection) -> str | None:
        """One request's reply. A handler that raises is answered, not fatal.

        ERRORS-01: an exception used to end the connection task, so every
        chat attached through the window reconnected and the request that
        failed got no answer at all.
        """
        assert self._message_handler is not None
        try:
            return await self._message_handler(raw, websocket)
        except websockets.exceptions.ConnectionClosed:
            raise
        except Exception:
            log.exception("request handler failed")
            error = build_error(
                "internal_error",
                "TST Desk hit an error handling that request. Nothing else was affected.",
                in_reply_to=_message_type(raw),
            )
            # In line like any reply (TD-5446): never ahead of an older push.
            # The caller sends it without yielding first.
            await self._await_turn(websocket, self._take_place(websocket))
            return error

    async def _on_connect(self, websocket: ServerConnection) -> None:
        """Handle a new client connection, requiring a token handshake."""
        self._connections.add(websocket)
        log.info(
            "client connected",
            # A host class only, never the phone's or remote client's IP
            # (audit of 0.5.10, LIVE2-01).
            extra={"extra_fields": {"remote": host_class(_peer_host(websocket.remote_address))}},
        )

        # Handshake: the first message must be a valid `hello`, or a
        # `pair` from a remote peer redeeming a code (TD-5014).
        device_id: str | None = None
        try:
            raw = await in_time(websocket.recv(), timeout=self._handshake_timeout)
            if not isinstance(raw, str):
                raise HandshakeError("bad_request", "Handshake must be text")
            if handshake_type(raw) == "pair":
                await self._redeem_pairing(websocket, raw)
                self._connections.discard(websocket)
                return
            hello = parse_hello(raw)
            validate_hello(hello)
            device_id = self._authenticate(websocket, hello.token)
            kind = self._devices.kind_of(device_id) if device_id is not None else None
            # A device key is that device on either listener (TD-5441).
            remote = device_id is not None or self._socket_is_remote(websocket)
            peer = classify(remote, kind, hello.features)
            await websocket.send(
                build_hello_ack(
                    machine_id=self._machine_id,
                    desktop_name=desktop_name(),
                    alerts=peer.alerts or ALERTS_FEATURE not in hello.features,
                    engine_version=__version__,
                )
            )
            if peer.alerts:
                # The library reads both again before each of its pings.
                websocket.ping_interval = websocket.ping_timeout = ALERT_PING_SECONDS
            else:
                self._handshaken.add(websocket)
            self._peers[websocket] = peer
            if device_id is not None:
                self._device_of[websocket] = device_id
                if kind is not None:
                    self._device_kind[websocket] = kind
                self._devices.touch_last_seen(device_id)
            log.info(
                "handshake ok",
                extra={"extra_fields": {"version": hello.version, "device_id": device_id}},
            )
        except HandshakeError as e:
            await self._send_and_close(websocket, e.code, e.message)
            self._connections.discard(websocket)
            return
        except TimeoutError:
            await self._send_and_close(
                websocket, "handshake_timeout", "No hello message within 10s"
            )
            self._connections.discard(websocket)
            return
        except websockets.exceptions.ConnectionClosed:
            self._connections.discard(websocket)
            return

        # Post-handshake: route messages to the daemon's message handler.
        try:
            if device_id is not None and not peer.alerts:
                await self._announce_presence(device_id)
            if self._on_handshake is not None:
                await self._on_handshake(websocket)
            async for raw in websocket:
                if websocket in self._cut:
                    break
                current = self._device_of.get(websocket)
                if current is not None:
                    self._devices.touch_last_seen(current)
                if self._message_handler is not None and isinstance(raw, str):
                    response = await self._answer(raw, websocket)
                    if response is not None:
                        await websocket.send(response)
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            self._connections.discard(websocket)
            self._handshaken.discard(websocket)
            self._device_of.pop(websocket, None)
            self._device_kind.pop(websocket, None)
            self._peers.pop(websocket, None)
            # A sender still waiting on this connection goes on and finds it closed.
            for place in self._send_lines.pop(websocket, ()):
                if not place.turn.done():
                    place.turn.set_result(None)
            self._backlog.pop(websocket, None)
            if self._on_disconnect is not None:
                await self._on_disconnect(websocket)
            # The id from the handshake, not the map: close_device() untracks
            # a removed device first, and its going is still news.
            if device_id is not None:
                self._devices.touch_last_seen(device_id)
                if not peer.alerts:
                    await self._announce_presence(device_id)
            log.info("client disconnected")

    async def _announce_presence(self, device_id: str) -> None:
        if self._on_device_presence is not None and not self._stopping:
            await self._on_device_presence(device_id)

    def _authenticate(self, websocket: ServerConnection, token: str) -> str | None:
        """Check a hello's token. Returns the device id when it is a device key.

        Loopback: a paired device's key (TD-5441) or the port-file token.
        Remote: a paired device's key (TD-5014) or the legacy
        ``remote-token`` (TD-3602). The legacy token is never taken on
        loopback, nor the port-file token remotely.

        A device key is looked up first and, on loopback, wins: it is that
        device, never taken for the window. Any process here can read the
        port file, so a device key on loopback reaches no further than the
        window token does; it reaches less, under that device's rules.

        An unreadable devices file is read again first. Still unreadable,
        a token that is neither is ``devices_unavailable``, not
        ``auth_failed``: the device's key may be fine, so it keeps it.
        """
        if not self._devices.available:
            self._devices.load()
        device_id = self._devices.verify(token)
        if device_id is not None:
            return device_id
        expected = self._remote_token if self._socket_is_remote(websocket) else self._token
        try:
            validate_token(token, expected)
        except HandshakeError:
            if self._devices.available:
                raise
            raise HandshakeError("devices_unavailable", DEVICES_UNAVAILABLE_MESSAGE) from None
        return None

    async def _redeem_pairing(self, websocket: ServerConnection, raw: str) -> None:
        """First-frame ``pair`` (TD-5014): spend the code, mint this device a key.

        Success sends ``pair_ok`` and closes 1000; the phone reconnects
        with ``hello``. Failures raise the typed handshake error. Only
        then is the device ``replaces`` names retired, so a phone that
        never got its new key still has a working old one.
        """
        if not self._socket_is_remote(websocket):
            raise HandshakeError(
                "bad_request",
                "This computer is already connected; pairing is for other devices.",
            )
        pair = parse_pair(raw)
        validate_version(pair.version)
        result = self._pairing.redeem(pair.code)
        if result == "locked":
            raise HandshakeError("pair_locked", PAIR_LOCKED_MESSAGE)
        if result != "ok":
            raise HandshakeError("pair_failed", PAIR_FAILED_MESSAGE)
        # The legacy token verifies to no device, so it retires nothing.
        replaced = self._devices.verify(pair.replaces) if pair.replaces else None
        try:
            device, token = self._devices.add(
                pair.device_name, avoid=(self._token, self._remote_token), kind=pair.kind
            )
        except (DeviceLimitError, OSError) as e:
            raise HandshakeError("pair_failed", PAIR_FAILED_MESSAGE) from e
        try:
            await websocket.send(
                build_pair_ok(device.id, device.name, token, desktop_name(), self._machine_id)
            )
        except websockets.exceptions.ConnectionClosed:
            # The phone never got its key; nobody could ever use this entry.
            self._forget(device.id, "could not remove an undelivered remote device")
            raise
        await websocket.close(1000)
        log.info(
            "pairing redeemed",
            extra={"extra_fields": {"device_id": device.id, "replaced": replaced}},
        )
        if replaced is not None:
            self._forget(replaced, "could not remove the replaced remote device")
            await self.close_device(replaced)
        if self._on_paired is not None:
            await self._on_paired(device)

    def _forget(self, device_id: str, failure: str) -> None:
        """Remove a device the pairing itself made stale; a failed write is logged."""
        try:
            self._devices.remove(device_id)
        except OSError:
            log.warning(failure, extra={"extra_fields": {"device_id": device_id}})

    async def _send_and_close(self, websocket: ServerConnection, code: str, message: str) -> None:
        """Send a typed error and close the connection."""
        log.warning(
            "handshake rejected",
            extra={"extra_fields": {"code": code, "message": message}},
        )
        with contextlib.suppress(websockets.exceptions.ConnectionClosed):
            await websocket.send(build_error(code, message))
        await websocket.close(1008, code)

    async def _auth_middleware(self, _connection: ServerConnection, _request: Any) -> None:
        """Accept connections; the token handshake is handled in TD-203.

        Returns None to allow the connection.
        """
        return None

    @property
    def client_count(self) -> int:
        return len(self._connections)


def create_port_file_path(data_dir: Path) -> Path:
    """Return the path to the port file in the given data directory."""
    return data_dir / _PORT_FILE


def read_port_file(data_dir: Path) -> dict[str, Any] | None:
    """Read ``port.json`` if it exists and is a JSON object.

    Returns None when the file is missing or unreadable. Field checks
    (live pid, non-empty token) are the client's: this is the same
    rendezvous the host reads, not a liveness verdict.
    """
    path = create_port_file_path(data_dir)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def _message_type(raw: str) -> str | None:
    """The request's ``type``, when it is a JSON object that names one."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    kind = data.get("type") if isinstance(data, dict) else None
    return kind if isinstance(kind, str) else None


def _peer_host(address: object) -> str:
    """The host part of a socket peer address (a tuple), or ``""``."""
    if isinstance(address, tuple) and address and isinstance(address[0], str):
        return address[0]
    return ""
