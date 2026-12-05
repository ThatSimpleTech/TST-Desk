"""TD-5446: the reply funnel scrubs a large reply on a worker thread, never skipping it."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import socket
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import websockets
import websockets.asyncio.server

from tstd import daemon as daemon_module
from tstd import ws as ws_module
from tstd.code_feed import FeedWatcher
from tstd.daemon import SCRUB_OFF_LOOP_CHARS, Daemon
from tstd.desktop.mock import MockDesktopDriver
from tstd.logging import REDACTED
from tstd.peer_policy import PeerView
from tstd.ws import WebSocketServer

# A GitHub-style token: a shape the scrubber always knows.
TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


class _Conn:
    """Like a websockets connection: the frame is written at once, then the send drains."""

    def __init__(self, drain: float = 0.01) -> None:
        self.drain = drain
        self.sent: list[str] = []

    async def send(self, payload: str) -> None:
        self.sent.append(payload)
        await asyncio.sleep(self.drain)  # yields, as a real drain can


def _viewer(daemon: Daemon, conn: _Conn) -> None:
    daemon.ws_server._handshaken.add(conn)  # type: ignore[arg-type]
    daemon.ws_server._peers[conn] = PeerView(remote=False, machine=False, viewer=True)  # type: ignore[index]


async def _sends_done(daemon: Daemon) -> list[Any]:
    """Wait for the sends broadcasts and deliveries left running (TD-5455)."""
    return await asyncio.gather(*daemon.ws_server._sending, return_exceptions=True)


async def _cancel_sends(daemon: Daemon) -> None:
    """Cancel the sends broadcasts and deliveries left running, as stop() does."""
    pending = list(daemon.ws_server._sending)
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


@pytest.fixture
async def daemon(tmp_path: Path) -> AsyncIterator[Daemon]:
    made = Daemon(data_dir=tmp_path / "data")
    try:
        yield made
    finally:
        await made._shutdown()


def _frame(text: str) -> str:
    return json.dumps({"type": "session_list", "sessions": [{"id": "s1", "title": text}]})


def _feed_folder(tmp_path: Path, field_chars: int) -> Path:
    folder = tmp_path / "feed"
    (folder / "cards").mkdir(parents=True)
    words = ("words " * field_chars)[:field_chars]
    for i in range(4):
        card = {"format": 1, "id": f"c{i}", "title": "t", "where": words, "now": words}
        (folder / "cards" / f"c{i}.json").write_text(json.dumps(card), encoding="utf-8")
    return folder


def _record_scrubs(monkeypatch: pytest.MonkeyPatch, delay: float = 0.0) -> list[str]:
    """Wrap the funnel's scrub; note the thread each call ran on."""
    real = daemon_module.scrub_wire_json
    threads: list[str] = []

    def scrub(payload: str) -> str:
        threads.append(threading.current_thread().name)
        time.sleep(delay)
        return real(payload)

    monkeypatch.setattr(daemon_module, "scrub_wire_json", scrub)
    return threads


@pytest.mark.parametrize(
    "size", [100, SCRUB_OFF_LOOP_CHARS - 200, SCRUB_OFF_LOOP_CHARS + 200, 4 << 20]
)
async def test_every_reply_is_scrubbed_whatever_its_size(daemon: Daemon, size: int) -> None:
    text = f"my token is {TOKEN} " + "x" * size
    out = await daemon._scrub_reply(_frame(text), _Conn())
    assert TOKEN not in out
    assert REDACTED in out
    assert json.loads(out)["sessions"][0]["title"].endswith("x" * 50)


@pytest.mark.parametrize(
    ("extra", "on_the_loop"), [(-1, True), (0, False), (1, False)], ids=["under", "at", "over"]
)
async def test_the_threshold_decides_where_the_scrub_runs(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch, extra: int, on_the_loop: bool
) -> None:
    threads = _record_scrubs(monkeypatch)
    empty = len(_frame(""))
    await daemon._scrub_reply(_frame("x" * (SCRUB_OFF_LOOP_CHARS + extra - empty)), _Conn())
    assert (threads == [threading.main_thread().name]) is on_the_loop
    assert len(threads) == 1


async def test_the_loop_keeps_running_while_a_large_reply_is_scrubbed(
    tmp_path: Path, daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Before TD-5446 a near-cap get_code_feed reply held the loop for the
    # whole scrub, so other connections' frames waited behind it.
    threads = _record_scrubs(monkeypatch, delay=0.3)
    folder = _feed_folder(tmp_path, 3_000)
    daemon._code_feed = FeedWatcher(lambda: folder, None)
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    running = asyncio.create_task(ticker())
    try:
        reply = await daemon._handle_message(json.dumps({"type": "get_code_feed"}), None)
        assert reply is not None and len(reply) >= SCRUB_OFF_LOOP_CHARS
        assert threads and threads[-1] != threading.main_thread().name
        assert json.loads(reply)["type"] == "code_feed"
        assert ticks >= 10  # the loop ran through 0.3 s of scrubbing
    finally:
        running.cancel()


async def test_a_push_made_during_the_scrub_arrives_after_the_reply(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review: the reply was built before a newer push; sent after it, the
    # client kept the older state.
    _record_scrubs(monkeypatch, delay=0.2)
    conn = _Conn()
    big = _frame("old " + "x" * SCRUB_OFF_LOOP_CHARS)

    async def answer() -> None:
        await conn.send(await daemon._scrub_reply(big, conn))

    replying = asyncio.create_task(answer())
    await asyncio.sleep(0.05)  # the scrub is under way
    pushed = asyncio.create_task(daemon.ws_server.send_to(conn, "PUSH newer"))
    await asyncio.gather(replying, pushed)
    assert pushed.result() is True
    assert [frame[:20] for frame in conn.sent] == [big[:20], "PUSH newer"]


async def test_a_session_list_pushed_by_the_hub_arrives_after_the_reply(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The review's case: hub._on_rows pushes a newer merged list to a viewer.
    _record_scrubs(monkeypatch, delay=0.2)
    conn = _Conn()
    big = _frame("old " + "x" * SCRUB_OFF_LOOP_CHARS)

    async def answer() -> None:
        await conn.send(await daemon._scrub_reply(big, conn))

    replying = asyncio.create_task(answer())
    await asyncio.sleep(0.05)
    await asyncio.gather(replying, daemon.hub._send(conn, "PUSH newer rows"))
    assert [frame[:20] for frame in conn.sent] == [big[:20], "PUSH newer rows"]


async def test_a_broadcast_waits_only_for_the_connection_whose_reply_is_scrubbing(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record_scrubs(monkeypatch, delay=0.3)
    busy, other = _Conn(), _Conn()
    for conn in (busy, other):
        _viewer(daemon, conn)
    big = _frame("x" * SCRUB_OFF_LOOP_CHARS)

    async def answer() -> None:
        await busy.send(await daemon._scrub_reply(big, busy))

    replying = asyncio.create_task(answer())
    await asyncio.sleep(0.05)
    started = time.perf_counter()
    broadcast = asyncio.create_task(daemon.ws_server.broadcast("EVENT"))
    await asyncio.sleep(0.02)
    assert other.sent == ["EVENT"]  # not held up by the busy connection
    assert busy.sent == []
    assert time.perf_counter() - started < 0.2
    await asyncio.gather(replying, broadcast)
    assert broadcast.result() == 2
    assert [frame[:5] for frame in busy.sent] == [big[:5], "EVENT"]


async def test_broadcasts_keep_their_order_at_a_fast_connection(daemon: Daemon) -> None:
    # Re-review: a send lock held across a slow reader's drain made the
    # second broadcast skip ahead at the other connections.
    a, b = _Conn(), _Conn()
    _viewer(daemon, a)
    _viewer(daemon, b)
    slow, fast = list(daemon.ws_server._handshaken)  # type: ignore[misc]
    slow.drain = 0.2  # whichever the broadcast visits first
    first = asyncio.create_task(daemon.ws_server.broadcast("FEED v1"))
    await asyncio.sleep(0.02)  # the first is draining into the slow reader
    second = asyncio.create_task(daemon.ws_server.broadcast("FEED v2"))
    await asyncio.gather(first, second)
    assert fast.sent == ["FEED v1", "FEED v2"]
    assert slow.sent == ["FEED v1", "FEED v2"]


async def test_an_older_push_is_not_overtaken_by_a_newer_small_reply(daemon: Daemon) -> None:
    # Re-review: a push queued behind a slow drain went out after a later
    # small reply, and the window kept the older list.
    conn = _Conn(drain=0.2)
    _viewer(daemon, conn)
    big_push = asyncio.create_task(daemon.ws_server.push(conn, "CODE_FEED"))
    await asyncio.sleep(0.02)  # the push is draining
    old_list = asyncio.create_task(daemon.hub._send(conn, "SESSION_LIST old"))
    await asyncio.sleep(0.02)

    async def answer() -> None:
        reply = json.dumps({"type": "session_list", "sessions": [], "v": "new"})
        await conn.send(await daemon._scrub_reply(reply, conn))

    await asyncio.gather(big_push, old_list, answer())
    assert conn.sent[:2] == ["CODE_FEED", "SESSION_LIST old"]
    assert json.loads(conn.sent[2])["v"] == "new"


async def test_a_slow_readers_drain_never_holds_up_the_next_frame(daemon: Daemon) -> None:
    conn = _Conn(drain=0.3)
    first = asyncio.create_task(daemon.ws_server.push(conn, "ONE"))
    await asyncio.sleep(0.02)
    second = asyncio.create_task(daemon.ws_server.push(conn, "TWO"))
    await asyncio.sleep(0.02)
    assert conn.sent == ["ONE", "TWO"]  # written while ONE still drains
    await asyncio.gather(first, second)


async def test_a_scrub_that_fails_leaves_the_line(daemon: Daemon) -> None:
    conn = _Conn()
    with pytest.raises(json.JSONDecodeError):
        await daemon._scrub_reply("{not json" + "x" * SCRUB_OFF_LOOP_CHARS, conn)
    await asyncio.wait_for(daemon.ws_server.push(conn, "AFTER"), 1)
    assert conn.sent == ["AFTER"]
    assert conn not in daemon.ws_server._send_lines


async def test_a_reply_cancelled_mid_scrub_lets_the_pushes_behind_it_go(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record_scrubs(monkeypatch, delay=0.3)
    conn = _Conn()
    replying = asyncio.create_task(daemon._scrub_reply(_frame("x" * SCRUB_OFF_LOOP_CHARS), conn))
    await asyncio.sleep(0.05)
    pushed = asyncio.create_task(daemon.ws_server.push(conn, "PUSH"))
    await asyncio.sleep(0.02)
    assert conn.sent == []  # waiting for the reply
    replying.cancel()
    await asyncio.wait_for(pushed, 1)
    assert conn.sent == ["PUSH"]


async def test_a_cancelled_broadcast_leaves_no_place_behind(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A broadcast returns once its places are taken (TD-5455); what can be
    # cancelled is the send it left running, as stop() does.
    _record_scrubs(monkeypatch, delay=0.3)
    busy = _Conn()
    _viewer(daemon, busy)
    replying = asyncio.create_task(daemon._scrub_reply(_frame("x" * SCRUB_OFF_LOOP_CHARS), busy))
    await asyncio.sleep(0.05)
    assert await daemon.ws_server.broadcast("EVENT") == 1
    await asyncio.sleep(0.02)
    await _cancel_sends(daemon)
    reply = await replying
    await busy.send(reply)
    await asyncio.wait_for(daemon.ws_server.push(busy, "LATER"), 1)
    assert busy.sent[1:] == ["LATER"]


async def test_a_broadcast_stuck_on_a_slow_reader_never_holds_up_another_connection(
    daemon: Daemon,
) -> None:
    # Second re-review: the broadcast held every connection's place while it
    # waited out one reader's drain, so a push to the window waited too.
    a, b = _Conn(), _Conn()
    _viewer(daemon, a)
    _viewer(daemon, b)
    slow, fast = list(daemon.ws_server._handshaken)  # type: ignore[misc]
    slow.drain = 1.0  # a phone that stopped reading
    broadcast = asyncio.create_task(daemon.ws_server.broadcast("BROADCAST"))
    await asyncio.sleep(0.02)
    live = asyncio.create_task(daemon.hub._send(fast, "LIVE"))
    await asyncio.sleep(0.1)
    assert fast.sent == ["BROADCAST", "LIVE"]
    await asyncio.gather(broadcast, live)
    assert broadcast.result() == 2


async def test_a_window_mid_scrub_is_not_held_up_by_a_slow_reader(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record_scrubs(monkeypatch, delay=0.2)
    a, b = _Conn(), _Conn()
    _viewer(daemon, a)
    _viewer(daemon, b)
    window, phone = list(daemon.ws_server._handshaken)  # type: ignore[misc]
    phone.drain = 1.5
    big = _frame("x" * SCRUB_OFF_LOOP_CHARS)

    async def answer() -> None:
        await window.send(await daemon._scrub_reply(big, window))

    replying = asyncio.create_task(answer())
    await asyncio.sleep(0.05)
    broadcast = asyncio.create_task(daemon.ws_server.broadcast("BROADCAST"))
    await asyncio.sleep(0.05)
    live = asyncio.create_task(daemon.hub._send(window, "LIVE"))
    await asyncio.sleep(0.4)  # the scrub ended at about 0.2 s
    assert [frame[:9] for frame in window.sent] == [big[:9], "BROADCAST", "LIVE"]
    await asyncio.gather(replying, broadcast, live)


async def test_an_error_reply_waits_behind_an_older_push(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Second re-review: a handler that raised was answered with no place in
    # the line, ahead of a push already waiting.
    _record_scrubs(monkeypatch, delay=0.2)
    conn = _Conn()
    _viewer(daemon, conn)
    big = _frame("x" * SCRUB_OFF_LOOP_CHARS)

    async def background_reply() -> None:  # an extraction result, say
        await conn.send(await daemon._scrub_reply(big, conn))

    background = asyncio.create_task(background_reply())
    await asyncio.sleep(0.02)
    push = asyncio.create_task(daemon.hub._send(conn, "PUSH older"))
    await asyncio.sleep(0.02)

    async def fails(_raw: str, _conn: object) -> str | None:
        raise RuntimeError("a handler bug")

    monkeypatch.setattr(daemon, "_dispatch_message", fails)
    daemon.ws_server._message_handler = daemon._handle_message
    error = await daemon.ws_server._answer(json.dumps({"type": "list_sessions"}), conn)  # type: ignore[arg-type]
    assert error is not None
    await conn.send(error)  # as _on_connect does
    await asyncio.gather(background, push)
    kinds = [json.loads(f)["type"] if f.startswith("{") else f for f in conn.sent]
    assert kinds == ["session_list", "PUSH older", "error"]
    assert conn not in daemon.ws_server._send_lines


@pytest.mark.parametrize("size", [100, SCRUB_OFF_LOOP_CHARS + 200])
async def test_any_object_can_be_the_connection(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    # CI: a caller passed a bare object(), which can't be weakly referenced,
    # and the send line raised TypeError. Its reply is scrubbed and returned.
    threads = _record_scrubs(monkeypatch)
    connection = object()
    out = await daemon._scrub_reply(_frame(f"my token is {TOKEN} " + "x" * size), connection)
    assert TOKEN not in out
    assert len(threads) == 1
    assert connection not in daemon.ws_server._send_lines


async def test_a_large_get_code_feed_reply_still_goes_through_the_funnel(
    tmp_path: Path, daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads = _record_scrubs(monkeypatch)
    folder = _feed_folder(tmp_path, 3_000)
    daemon._code_feed = FeedWatcher(lambda: folder, None)
    reply: Any = await daemon._handle_message(json.dumps({"type": "get_code_feed"}), None)
    assert len(reply) >= SCRUB_OFF_LOOP_CHARS
    assert len(threads) == 1
    assert json.loads(reply)["type"] == "code_feed"


# ── Every connection at once (TD-5452) ──────────────────────────────────
# The session and machine list updates, cu_permissions and send_to_device sent
# to one connection after another: the second waited out the first's drain
# (1.005 s behind a reader draining 1.0 s).


def _first_is_slow(conns: list[Any]) -> tuple[_Conn, _Conn]:
    slow, fast = conns
    slow.drain = 1.0  # a phone that stopped reading, reached first
    return slow, fast


def _two_viewers(daemon: Daemon) -> tuple[_Conn, _Conn]:
    for conn in (_Conn(), _Conn()):
        _viewer(daemon, conn)
    return _first_is_slow(daemon.ws_server.viewer_connections())


def _two_attached(daemon: Daemon) -> tuple[_Conn, _Conn]:
    daemon.desktop_driver = MockDesktopDriver(permission_denied=True)
    daemon._attached_clients["sess-1"] = {_Conn(), _Conn()}  # type: ignore[arg-type]
    return _first_is_slow(list(daemon._attached_clients["sess-1"]))


def _two_of_a_device(daemon: Daemon) -> tuple[_Conn, _Conn]:
    for conn in (_Conn(), _Conn()):
        daemon.ws_server._device_of[conn] = "dev-1"  # type: ignore[index]
    return _first_is_slow(daemon.ws_server.connections_of("dev-1"))


FAN_OUTS = {
    "session list": (_two_viewers, lambda daemon: daemon.hub._on_rows(True, None)),
    "machine list": (_two_viewers, lambda daemon: daemon.hub._on_machines()),
    "cu_permissions": (
        _two_attached,
        lambda daemon: daemon._emit_cu_permissions("sess-1", first_run=True),
    ),
    "send_to_device": (
        _two_of_a_device,
        lambda daemon: daemon.ws_server.send_to_device("dev-1", lambda conn: "FRAME"),
    ),
}


@pytest.mark.parametrize("path", list(FAN_OUTS))
async def test_a_slow_reader_never_holds_up_the_next_connection(daemon: Daemon, path: str) -> None:
    make, send = FAN_OUTS[path]
    slow, fast = make(daemon)
    sending = asyncio.create_task(send(daemon))
    await asyncio.sleep(0.1)
    assert len(fast.sent) == 1  # on main: only once the slow reader's 1 s drain ended
    assert len(slow.sent) == 1
    await sending


async def test_a_delivery_keeps_its_place_behind_older_frames(daemon: Daemon) -> None:
    slow, fast = _Conn(drain=0.3), _Conn()
    older = asyncio.create_task(daemon.ws_server.push(slow, "OLDER"))
    await asyncio.sleep(0)
    delivering = asyncio.create_task(daemon.ws_server.deliver([(slow, "NEW"), (fast, "NEW")]))
    newer = asyncio.create_task(daemon.ws_server.push(slow, "NEWER"))
    await asyncio.sleep(0.05)
    assert fast.sent == ["NEW"]
    await asyncio.gather(older, delivering, newer)
    assert slow.sent == ["OLDER", "NEW", "NEWER"]
    assert delivering.result() == 2


async def test_a_cancelled_delivery_leaves_no_place_behind(daemon: Daemon) -> None:
    slow, fast = _Conn(drain=5.0), _Conn()
    assert await daemon.ws_server.deliver([(slow, "A"), (fast, "A")]) == 2  # TD-5455
    await asyncio.sleep(0.05)
    await _cancel_sends(daemon)
    await asyncio.wait_for(daemon.ws_server.push(fast, "LATER"), 1)
    assert fast.sent == ["A", "LATER"]
    assert not daemon.ws_server._send_lines


async def test_send_to_device_skips_a_connection_that_closed(daemon: Daemon) -> None:
    class _Closed(_Conn):
        async def send(self, payload: str) -> None:
            raise websockets.exceptions.ConnectionClosedOK(None, None)

    open_conn, closed = _Conn(), _Closed()
    for conn in (open_conn, closed):
        daemon.ws_server._device_of[conn] = "dev-1"  # type: ignore[index]
    # It returns once both have a place (TD-5455); the closed one's send fails quietly.
    assert await daemon.ws_server.send_to_device("dev-1", lambda conn: "FRAME") == 2
    assert sorted(await _sends_done(daemon)) == [False, True]
    assert open_conn.sent == ["FRAME"]


async def test_a_delivery_waits_behind_a_reply_being_scrubbed(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record_scrubs(monkeypatch, delay=0.2)
    busy, other = _Conn(), _Conn()
    big = _frame("old " + "x" * SCRUB_OFF_LOOP_CHARS)

    async def answer() -> None:
        await busy.send(await daemon._scrub_reply(big, busy))

    replying = asyncio.create_task(answer())
    await asyncio.sleep(0.05)  # the scrub is under way
    delivering = asyncio.create_task(daemon.ws_server.deliver([(busy, "NEW"), (other, "NEW")]))
    await asyncio.sleep(0.05)
    assert other.sent == ["NEW"]  # not held up by the other connection's reply
    await asyncio.gather(replying, delivering)
    assert [frame[:20] for frame in busy.sent] == [big[:20], "NEW"]


async def test_a_frame_that_cannot_be_built_leaves_no_place_behind(daemon: Daemon) -> None:
    # Review: places were taken while the frames were built, so one that
    # raised left the connections before it a place never sent from.
    first, second = _Conn(), _Conn()
    for conn in (first, second):
        daemon.ws_server._device_of[conn] = "dev-1"  # type: ignore[index]

    def frame_for(conn: Any) -> str:
        if conn is daemon.ws_server.connections_of("dev-1")[1]:
            raise ValueError("no frame")
        return "FRAME"

    with pytest.raises(ValueError, match="no frame"):
        await daemon.ws_server.send_to_device("dev-1", frame_for)
    assert not daemon.ws_server._send_lines
    await asyncio.wait_for(daemon.ws_server.push(first, "LATER"), 1)
    assert first.sent == ["LATER"]


@pytest.mark.parametrize("conns", [1, 2])
async def test_a_delivery_cancelled_before_it_sends_leaves_no_place(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch, conns: int
) -> None:
    # Cancelled while every frame still waits behind a reply being scrubbed;
    # each connection's frame is sent from its own task (TD-5455).
    _record_scrubs(monkeypatch, delay=0.2)
    targets = [_Conn() for _ in range(conns)]
    big = _frame("x" * SCRUB_OFF_LOOP_CHARS)

    async def answer(conn: _Conn) -> None:
        await conn.send(await daemon._scrub_reply(big, conn))

    replying = [asyncio.create_task(answer(conn)) for conn in targets]
    await asyncio.sleep(0.05)
    assert await daemon.ws_server.deliver([(c, "NEW") for c in targets]) == conns  # TD-5455
    await asyncio.sleep(0.01)
    await _cancel_sends(daemon)
    await asyncio.gather(*replying)
    for conn in targets:
        await asyncio.wait_for(daemon.ws_server.push(conn, "LATER"), 1)
        assert [frame[:5] for frame in conn.sent] == [big[:5], "LATER"]
    assert not daemon.ws_server._send_lines


async def test_a_delivery_cancelled_before_its_tasks_start_leaves_no_place(
    daemon: Daemon,
) -> None:
    # Re-review: cancelled before the gather's tasks ran, the places they
    # would have left stayed in the lines.
    first, second = _Conn(), _Conn()
    delivering = asyncio.create_task(daemon.ws_server.deliver([(first, "X"), (second, "X")]))
    await asyncio.sleep(0)  # the delivery took its places and made its tasks (TD-5455)
    await _cancel_sends(daemon)  # before any of them started
    assert await delivering == 2
    assert not daemon.ws_server._send_lines
    assert first.sent == second.sent == []


async def test_a_reader_that_stopped_reading_never_holds_up_anothers_pings(
    daemon: Daemon,
) -> None:
    # Review: the ping loop sent to one client after another, so a stuck
    # reader held every other client's ping up by its drain.
    slow, fast = _Conn(drain=1.0), _Conn()
    for conn in (slow, fast):
        daemon.ws_server._handshaken.add(conn)  # type: ignore[arg-type]
    daemon.ws_server._ping_interval = 0.05
    pinging = asyncio.create_task(daemon.ws_server._ping_loop())
    try:
        await asyncio.sleep(0.4)
    finally:
        pinging.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pinging
    assert len(fast.sent) >= 4  # on main: 1 (the next only after the slow drain)
    assert len(slow.sent) == 1  # no pings piled up behind its drain


# ── A producer never waits for its slowest reader (TD-5455) ─────────────
# A broadcast or delivery returned only once its slowest connection had its
# frame, so a producer sending two in a row waited out a slow reader between
# them and the second reached every other connection that much later. It now
# returns once every place is taken; a connection whose line passes the limit
# is closed, and its client reconnects and reads its state again.


class _Stuck(_Conn):
    """A reader that stopped reading: a send never drains until it is closed."""

    def __init__(self) -> None:
        super().__init__()
        self.closed_with: list[tuple[int, str]] = []
        self._gone = asyncio.Event()

    async def send(self, payload: str) -> None:
        if self._gone.is_set():
            raise websockets.exceptions.ConnectionClosedError(None, None)
        self.sent.append(payload)
        await self._gone.wait()
        raise websockets.exceptions.ConnectionClosedError(None, None)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed_with.append((code, reason))
        self._gone.set()


@pytest.mark.parametrize("path", list(FAN_OUTS))
async def test_a_producer_never_waits_for_a_slow_reader(daemon: Daemon, path: str) -> None:
    make, send = FAN_OUTS[path]
    slow, fast = make(daemon)
    started = time.perf_counter()
    await send(daemon)
    await send(daemon)
    took = time.perf_counter() - started
    assert took < 0.5  # on main: past the slow reader's 1 s drain
    await asyncio.sleep(0.05)
    assert len(fast.sent) == 2  # the second did not wait for the slow reader either
    await _sends_done(daemon)
    assert len(slow.sent) == 2


async def test_two_broadcasts_in_a_row_reach_a_fast_reader_at_once(daemon: Daemon) -> None:
    slow, fast = _Conn(drain=1.0), _Conn()
    for conn in (slow, fast):
        _viewer(daemon, conn)
    started = time.perf_counter()
    assert await daemon.ws_server.broadcast("ONE") == 2
    assert await daemon.ws_server.broadcast("TWO") == 2
    assert time.perf_counter() - started < 0.5  # on main: about 1 s
    await asyncio.sleep(0.05)
    assert fast.sent == ["ONE", "TWO"]
    await _sends_done(daemon)
    assert slow.sent == ["ONE", "TWO"]  # in order, after its drains


async def test_a_reader_too_many_frames_behind_is_closed(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ws_module, "MAX_QUEUED_FRAMES", 3)
    stuck, fast = _Stuck(), _Conn(drain=0)
    for conn in (stuck, fast):
        _viewer(daemon, conn)
    for n in range(5):
        await daemon.ws_server.broadcast(f"F{n}")
        await asyncio.sleep(0.01)  # the fast reader drains each
    await _sends_done(daemon)
    assert stuck.closed_with == [(1013, "too far behind")]  # once
    # Each frame is written at once and never drains: past 3 it is closed. The
    # one that passed the limit may still be written before the close lands.
    assert stuck.sent[:3] == ["F0", "F1", "F2"]
    assert "F4" not in stuck.sent
    assert fast.sent == [f"F{n}" for n in range(5)]
    assert stuck not in daemon.ws_server._send_lines
    assert stuck not in daemon.ws_server._backlog
    assert not daemon.ws_server._closing_behind


async def test_a_frame_draining_into_a_stuck_reader_still_counts(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A frame leaves the line when its write starts and then waits in the
    # write buffer until it drains: the backlog counts it until then.
    monkeypatch.setattr(ws_module, "MAX_QUEUED_FRAMES", 3)
    stuck = _Stuck()
    _viewer(daemon, stuck)
    for n in range(3):
        await daemon.ws_server.broadcast(f"F{n}")
        await asyncio.sleep(0.02)  # each written, none drained
    assert stuck.sent == ["F0", "F1", "F2"]
    assert stuck not in daemon.ws_server._send_lines  # the line alone is empty
    assert daemon.ws_server._backlog[stuck] == [3, 6]
    assert stuck.closed_with == []
    await daemon.ws_server.broadcast("F3")
    await _sends_done(daemon)
    assert stuck.closed_with == [(1013, "too far behind")]


async def test_a_reader_too_many_characters_behind_is_closed(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ws_module, "MAX_QUEUED_CHARS", 1000)
    stuck = _Stuck()
    _viewer(daemon, stuck)
    await daemon.ws_server.broadcast("x" * 600)
    assert stuck.closed_with == []  # 600 waiting: under the limit
    await daemon.ws_server.broadcast("y" * 600)
    await _sends_done(daemon)
    assert stuck.closed_with == [(1013, "too far behind")]


async def test_a_reader_being_closed_gets_no_more_frames(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ws_module, "MAX_QUEUED_FRAMES", 1)
    stuck = _Stuck()

    async def slow_close(code: int = 1000, reason: str = "") -> None:
        await asyncio.sleep(0.2)  # a close handshake still under way
        await _Stuck.close(stuck, code, reason)

    stuck.close = slow_close  # type: ignore[method-assign]
    _viewer(daemon, stuck)
    await daemon.ws_server.broadcast("A")
    await daemon.ws_server.broadcast("B")  # passes the limit: closing starts
    assert await daemon.ws_server.broadcast("C") == 0
    assert await daemon.ws_server.deliver([(stuck, "D")]) == 0
    await _sends_done(daemon)
    assert stuck.sent == ["A", "B"]  # B was in line before the close began
    assert stuck.closed_with == [(1013, "too far behind")]


async def test_a_reader_within_the_limits_is_never_closed(daemon: Daemon) -> None:
    # The limits as shipped: a slow but reading connection with 200 frames
    # waiting is far past anything measured, and still under them.
    slow = _Conn(drain=0.05)
    closes: list[tuple[int, str]] = []

    async def close(code: int = 1000, reason: str = "") -> None:
        closes.append((code, reason))

    slow.close = close  # type: ignore[attr-defined]
    _viewer(daemon, slow)
    deepest = 0
    for n in range(200):
        await daemon.ws_server.broadcast(f"F{n}")
        deepest = max(deepest, daemon.ws_server._backlog.get(slow, [0])[0])
    assert deepest > 100  # far behind, and still under the limit
    await _sends_done(daemon)
    assert slow.sent == [f"F{n}" for n in range(200)]
    assert closes == []


async def test_the_backlog_counts_each_frame_until_its_send_drains(daemon: Daemon) -> None:
    slow = _Conn(drain=0.2)
    _viewer(daemon, slow)
    await daemon.ws_server.broadcast("a" * 10)
    await daemon.ws_server.deliver([(slow, "b" * 20)])
    assert daemon.ws_server._backlog[slow] == [2, 30]
    await asyncio.sleep(0.05)  # both written, both still draining
    assert slow.sent == ["a" * 10, "b" * 20]
    assert slow not in daemon.ws_server._send_lines
    assert daemon.ws_server._backlog[slow] == [2, 30]
    await _sends_done(daemon)
    assert slow not in daemon.ws_server._backlog


async def test_stop_ends_the_sends_left_running(tmp_path: Path) -> None:
    server = WebSocketServer(data_dir=tmp_path, ping_interval=0)
    await server.start()
    stuck = _Stuck()
    server._handshaken.add(stuck)  # type: ignore[arg-type]
    server._peers[stuck] = PeerView(remote=False, machine=False, viewer=True)  # type: ignore[index]
    assert await server.broadcast("A") == 1
    assert await server.broadcast("B") == 1
    await asyncio.sleep(0.02)
    await asyncio.wait_for(server.stop(), 5)
    assert not server._sending


async def test_a_push_that_passes_the_limit_closes_a_real_reader_that_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review: the library's close waits for the write buffer to drain before
    # its own timeout starts, so a reader that stopped reading kept a
    # connection closing for good when the frame past the limit was a push
    # (nothing sent after it to time the close out).
    monkeypatch.setattr(ws_module, "MAX_QUEUED_FRAMES", 5)
    server = WebSocketServer(data_dir=tmp_path, ping_interval=0)
    conns: list[Any] = []

    async def handler(conn: Any) -> None:
        server._handshaken.add(conn)
        server._peers[conn] = PeerView(remote=False, machine=False, viewer=True)
        conn.transport.get_extra_info("socket").setsockopt(
            socket.SOL_SOCKET, socket.SO_SNDBUF, 4096
        )
        conns.append(conn)
        await conn.wait_closed()

    async with websockets.asyncio.server.serve(handler, "127.0.0.1", 0) as listener:
        port = listener.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        key = base64.b64encode(os.urandom(16)).decode()
        writer.write(
            (
                "GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        assert (await reader.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 101")
        # From here the client never reads again.
        for _ in range(100):
            if conns:
                break
            await asyncio.sleep(0.01)
        conn = conns[0]
        for _ in range(5):
            await server.broadcast("x" * 100_000)
        assert server._backlog[conn][0] == 5
        pushing = asyncio.create_task(server.push(conn, "y" * 100_000))
        await asyncio.wait_for(conn.wait_closed(), 5)  # on the first fix: never
        assert not server._closing_behind
        with contextlib.suppress(websockets.exceptions.ConnectionClosed):
            await pushing
        await asyncio.wait_for(asyncio.gather(*server._sending, return_exceptions=True), 5)
        writer.close()
