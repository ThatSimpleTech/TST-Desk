"""ERRORS-01: one request that fails inside the daemon is answered, and the connection lives."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import ServerConnection

from tstd.protocol import PROTOCOL_VERSION
from tstd.ws import WebSocketServer


async def _handler(raw: str, _ws: ServerConnection) -> str | None:
    if json.loads(raw)["type"] == "explode":
        raise RuntimeError("a bug in one handler")
    return json.dumps({"type": "pong_reply"})


@pytest.mark.asyncio
async def test_a_failing_request_gets_an_error_and_the_socket_stays_open(tmp_path: Path) -> None:
    server = WebSocketServer(tmp_path, ping_interval=0, message_handler=_handler)
    await server.start()
    try:
        async with connect(f"ws://127.0.0.1:{server.port}") as ws:
            await ws.send(
                json.dumps({"type": "hello", "token": server.token, "version": PROTOCOL_VERSION})
            )
            assert json.loads(await ws.recv())["type"] == "hello_ack"
            await ws.send(json.dumps({"type": "explode"}))
            error = json.loads(await ws.recv())
            assert error["type"] == "error"
            assert error["code"] == "internal_error"
            assert error["in_reply_to"] == "explode"
            assert "a bug in one handler" not in error["message"]
            # The same connection still answers the next request.
            await ws.send(json.dumps({"type": "ping_request"}))
            assert json.loads(await ws.recv())["type"] == "pong_reply"
    finally:
        await server.stop()


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX modes")
@pytest.mark.asyncio
async def test_opening_a_read_only_folder_says_so(tmp_path: Path) -> None:
    from tstd.daemon import Daemon
    from tstd.protocol import OpenWorkspace

    folder = tmp_path / "read-only"
    folder.mkdir()
    folder.chmod(0o555)
    try:
        daemon = Daemon(data_dir=tmp_path / "data")
        reply = await daemon._dispatch_message(
            OpenWorkspace(path=str(folder)).model_dump_json(), None
        )
        assert reply is not None
        error = json.loads(reply)
        assert error["code"] == "workspace_not_writable"
        assert str(folder) in error["message"]
    finally:
        folder.chmod(0o755)
