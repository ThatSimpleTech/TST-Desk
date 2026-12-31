"""How an answer looks on the line: HTTP, the stream's events, the provider's JSON."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any

from .answers import Answer, Piece, Text, Think, Tool

#: Before the pieces of a streamed answer.
STREAM = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n"


async def request(reader: asyncio.StreamReader) -> tuple[str, str, dict[str, str], bytes]:
    """The next request on the line: its method, path, headers and body."""
    head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
    first, *lines = head.rstrip("\r\n").split("\r\n")
    method, path, _version = first.split(" ", 2)
    pairs = [line.split(":", 1) for line in lines]
    headers = {name.strip().lower(): value.strip() for name, value in pairs}
    return method, path, headers, await reader.readexactly(int(headers.get("content-length", "0")))


def reply(
    writer: asyncio.StreamWriter,
    status: int,
    body: bytes,
    headers: Mapping[str, str] | None = None,
) -> None:
    """A whole answer."""
    lines = [f"HTTP/1.1 {status} {'OK' if status == 200 else 'Refused'}"]
    lines += [f"{name}: {value}" for name, value in (headers or {}).items()]
    lines += ["Content-Type: application/json", f"Content-Length: {len(body)}", "", ""]
    writer.write("\r\n".join(lines).encode("latin-1") + body)


def chunk(writer: asyncio.StreamWriter, data: bytes) -> None:
    """A part of a streamed answer."""
    writer.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")


def event(
    writer: asyncio.StreamWriter,
    name: str,
    model: str,
    delta: dict[str, Any] | None,
    finish: str | None = None,
    usage: dict[str, Any] | None = None,
) -> None:
    """One event of the stream; without a *delta* the last one, that has the usage."""
    choices = [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": finish}]
    event: dict[str, Any] = {
        "id": f"answer-{name}",
        "object": "chat.completion.chunk",
        "model": model,
        "choices": choices,
    }
    if usage is not None:
        event["usage"] = usage
    text = json.dumps(event, ensure_ascii=False)
    if any("\ud800" <= sign <= "\udfff" for sign in text):  # half a sign has no bytes of its own
        text = json.dumps(event)
    chunk(writer, b"data: " + text.encode() + b"\n\n")


def deltas(piece: Piece, index: int, name: str) -> list[dict[str, Any]]:
    """The parts of one piece as the stream carries them."""
    if isinstance(piece, Text):
        return [{"content": piece.text}]
    if isinstance(piece, Think):
        return [{"reasoning_content": piece.text}]
    if not isinstance(piece, Tool):
        return []
    head = {
        "index": index,
        "id": f"call_{name}_{index}",
        "type": "function",
        "function": {"name": piece.name, "arguments": ""},
    }
    rest = [{"index": index, "function": {"arguments": text}} for text in piece.pieces]
    return [{"tool_calls": [part]} for part in [head, *rest]]


def whole(name: str, model: str, answer: Answer, usage: dict[str, Any]) -> dict[str, Any]:
    """The same answer in one piece, for a request that asked for no stream."""
    message: dict[str, Any] = {
        "role": "assistant",
        "content": "".join(p.text for p in answer.pieces if isinstance(p, Text)) or None,
    }
    tools = [p for p in answer.pieces if isinstance(p, Tool)]
    if tools:
        message["tool_calls"] = [
            {
                "id": f"call_{name}_{i}",
                "type": "function",
                "function": {"name": t.name, "arguments": "".join(t.pieces)},
            }
            for i, t in enumerate(tools)
        ]
    return {
        "id": f"answer-{name}",
        "object": "chat.completion",
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": answer.finish_reason}],
        "usage": usage,
    }
