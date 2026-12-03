"""TD-5446: the reply funnel scrubs a large reply on a worker thread, never skipping it."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tstd import daemon as daemon_module
from tstd.code_feed import FeedWatcher
from tstd.daemon import SCRUB_OFF_LOOP_CHARS, Daemon
from tstd.logging import REDACTED
from tstd.peer_policy import PeerView

# A GitHub-style token: a shape the scrubber always knows.
TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


class _Conn:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, payload: str) -> None:
        self.sent.append(payload)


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
        daemon.ws_server._handshaken.add(conn)  # type: ignore[arg-type]
        daemon.ws_server._peers[conn] = PeerView(remote=False, machine=False, viewer=False)  # type: ignore[index]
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
