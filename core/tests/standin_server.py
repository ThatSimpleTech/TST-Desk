"""A model server on loopback for tests that go over a real connection.

``StandIn(answer)`` serves HTTP on 127.0.0.1. ``answer`` gets each request
and returns what to send back: ``Reply`` for JSON, ``Events`` for an event
stream. Every request is kept on ``calls``, so a test reads the exact path,
headers and body the app sent.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Call:
    """One request as it arrived."""

    method: str
    path: str
    headers: dict[str, str]
    body: dict[str, Any]


@dataclass(frozen=True)
class Reply:
    """A JSON answer."""

    data: Any
    status: int = 200


@dataclass(frozen=True)
class Events:
    """An event stream: each item is one event's data, a dict or a raw string.

    A dict with a ``type`` is sent under that event name as well, as the
    servers with named events do. ``hold`` keeps the stream open after the
    last event, until the caller hangs up.
    """

    items: Sequence[dict[str, Any] | str] = field(default_factory=tuple)
    hold: bool = False


class StandIn:
    """An HTTP model server on loopback, answered by *answer*."""

    def __init__(self, answer: Callable[[Call], Reply | Events]) -> None:
        self._answer = answer
        self.calls: list[Call] = []
        # The caller closed the connection while a held stream was open.
        self.hung_up = asyncio.Event()

    async def __aenter__(self) -> StandIn:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.origin = f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"
        self.url = f"{self.origin}/v1"
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self._server.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            request_line, *lines = head.strip().split("\r\n")
            method, path, _version = request_line.split(" ")
            headers = {
                name.strip().lower(): value.strip()
                for name, value in (line.split(":", 1) for line in lines)
            }
            size = int(headers.get("content-length", "0"))
            raw = await reader.readexactly(size) if size else b""
            call = Call(method, path, headers, json.loads(raw) if raw else {})
            self.calls.append(call)
            reply = self._answer(call)
            if isinstance(reply, Events):
                await self._stream(reader, writer, reply)
            else:
                payload = json.dumps(reply.data).encode()
                writer.write(
                    f"HTTP/1.1 {reply.status} X\r\nContent-Type: application/json\r\n"
                    f"Connection: close\r\nContent-Length: {len(payload)}\r\n\r\n".encode()
                )
                writer.write(payload)
                await writer.drain()
        writer.close()

    async def _stream(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, reply: Events
    ) -> None:
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
        )
        for item in reply.items:
            if isinstance(item, dict):
                if "type" in item:
                    writer.write(f"event: {item['type']}\n".encode())
                item = json.dumps(item)
            writer.write(f"data: {item}\n\n".encode())
        await writer.drain()
        if reply.hold:
            await reader.read()
            self.hung_up.set()


USAGE = {"prompt_tokens": 50, "completion_tokens": 7, "total_tokens": 57}


def chat_reply(call: Call, text: str) -> Reply | Events:
    """*text* as a Chat Completions server answers, streamed when asked to."""
    if not call.body.get("stream"):
        choice = {
            "index": 0,
            "message": {"role": "assistant", "content": text},
            "finish_reason": "stop",
        }
        return Reply({"id": "c1", "model": "m", "choices": [choice], "usage": USAGE})
    return Events(
        (
            {"id": "c1", "choices": [{"index": 0, "delta": {"content": text}}]},
            {"id": "c1", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"id": "c1", "choices": [], "usage": USAGE},
            "[DONE]",
        )
    )
