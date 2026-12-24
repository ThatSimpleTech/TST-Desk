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
RESPONSES_USAGE = {
    "input_tokens": 50,
    "input_tokens_details": {"cached_tokens": 30, "cache_write_tokens": 5},
    "output_tokens": 7,
    "output_tokens_details": {"reasoning_tokens": 4},
    "total_tokens": 57,
}


def chat_reply(call: Call, text: str, usage: dict[str, Any] = USAGE) -> Reply | Events:
    """*text* as a Chat Completions server answers, streamed when asked to."""
    if not call.body.get("stream"):
        choice = {
            "index": 0,
            "message": {"role": "assistant", "content": text},
            "finish_reason": "stop",
        }
        return Reply({"id": "c1", "model": "m", "choices": [choice], "usage": usage})
    return Events(
        (
            {"id": "c1", "choices": [{"index": 0, "delta": {"content": text}}]},
            {"id": "c1", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"id": "c1", "choices": [], "usage": usage},
            "[DONE]",
        )
    )


def reasoning_item(ident: str = "rs_1", sealed: str = "c2VhbGVk") -> dict[str, Any]:
    """A Responses API reasoning item as ``store: false`` returns it."""
    return {"type": "reasoning", "id": ident, "summary": [], "encrypted_content": sealed}


def text_item(text: str, **extra: Any) -> dict[str, Any]:
    part = {"type": "output_text", "text": text, "annotations": []}
    return {
        "type": "message",
        "id": "msg_1",
        "status": "completed",
        "role": "assistant",
        "content": [part],
        **extra,
    }


def call_item(call_id: str, name: str, arguments: str) -> dict[str, Any]:
    return {
        "type": "function_call",
        "id": f"fc_{call_id}",
        "call_id": call_id,
        "name": name,
        "arguments": arguments,
        "status": "completed",
    }


def responses_reply(call: Call, *output: dict[str, Any], **over: Any) -> Reply | Events:
    """*output* as the Responses API answers, streamed when asked to."""
    done = {
        "id": "resp_1",
        "object": "response",
        "model": call.body.get("model"),
        "status": "completed",
        "error": None,
        "incomplete_details": None,
        "output": list(output),
        "usage": RESPONSES_USAGE,
        **over,
    }
    if not call.body.get("stream"):
        return Reply(done)
    events: list[dict[str, Any]] = [
        {"type": "response.created", "response": {**done, "status": "in_progress", "output": []}}
    ]
    for index, item in enumerate(output):
        at = {"output_index": index, "item_id": item["id"]}
        opened = {**item, "status": "in_progress"}
        if item["type"] == "function_call":
            opened["arguments"] = ""
        if item["type"] == "message":
            opened["content"] = []
        events.append({"type": "response.output_item.added", "output_index": index, "item": opened})
        if item["type"] == "function_call":
            whole = item["arguments"]
            for piece in (whole[:5], whole[5:]):
                events.append(
                    {"type": "response.function_call_arguments.delta", **at, "delta": piece}
                )
            events.append(
                {"type": "response.function_call_arguments.done", **at, "arguments": whole}
            )
        if item["type"] == "message":
            for number, part in enumerate(item["content"]):
                kind = "refusal" if part["type"] == "refusal" else "output_text"
                text = part.get("refusal") or part.get("text")
                here = {**at, "content_index": number}
                events.append({"type": f"response.{kind}.delta", **here, "delta": text})
                events.append({"type": f"response.{kind}.done", **here})
        events.append({"type": "response.output_item.done", "output_index": index, "item": item})
    events.append({"type": f"response.{done['status']}", "response": done})
    return Events([{**event, "sequence_number": n} for n, event in enumerate(events)])


# ── Anthropic's Messages API ─────────────────────────────────────────────

MESSAGES_USAGE = {
    "input_tokens": 15,
    "cache_creation_input_tokens": 5,
    "cache_read_input_tokens": 30,
    "output_tokens": 7,
}


def thinking_block(text: str = "", signature: str = "c2VhbGVk") -> dict[str, Any]:
    """A thinking block; the text is empty unless a summary was asked for."""
    return {"type": "thinking", "thinking": text, "signature": signature}


def text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def tool_block(ident: str, name: str, given: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tool_use", "id": ident, "name": name, "input": given}


def messages_reply(
    call: Call,
    *content: dict[str, Any],
    stop_reason: str = "end_turn",
    usage: dict[str, Any] = MESSAGES_USAGE,
    **over: Any,
) -> Reply | Events:
    """*content* as the Messages API answers, streamed when asked to."""
    whole = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": call.body.get("model"),
        "content": list(content),
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": usage,
        **over,
    }
    if not call.body.get("stream"):
        return Reply(whole)
    begun = {**whole, "content": [], "stop_reason": None, "usage": {**usage, "output_tokens": 1}}
    events: list[dict[str, Any]] = [{"type": "message_start", "message": begun}, {"type": "ping"}]
    for index, block in enumerate(content):
        opened, deltas = _opened(block)
        events.append({"type": "content_block_start", "index": index, "content_block": opened})
        for delta in deltas:
            events.append({"type": "content_block_delta", "index": index, "delta": delta})
        events.append({"type": "content_block_stop", "index": index})
    ending = {"stop_reason": stop_reason, "stop_sequence": None, **over}
    total = {"output_tokens": usage["output_tokens"]}
    events.append({"type": "message_delta", "delta": ending, "usage": total})
    events.append({"type": "message_stop"})
    return Events(events)


def _opened(block: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """*block* as a stream opens it, and the deltas that fill it."""
    if block["type"] == "text":
        text = block["text"]
        pieces = [{"type": "text_delta", "text": part} for part in (text[:3], text[3:])]
        return {**block, "text": ""}, pieces
    if block["type"] == "thinking":
        shown = [{"type": "thinking_delta", "thinking": block["thinking"]}]
        sealed = [{"type": "signature_delta", "signature": block["signature"]}]
        return {**block, "thinking": "", "signature": ""}, [*shown, *sealed]
    if block["type"] == "tool_use":
        given = json.dumps(block["input"]) if block["input"] else ""
        parts = ["", given[:5], given[5:]] if given else [""]
        pieces = [{"type": "input_json_delta", "partial_json": part} for part in parts]
        return {**block, "input": {}}, pieces
    return block, []


class PromptCache:
    """What a server that caches on request has kept, counted in characters.

    A prompt is kept up to its last block, and only when the request has the
    marker. One without it reads nothing either.
    """

    def __init__(self) -> None:
        self._kept: list[list[str]] = []

    def split(self, body: dict[str, Any]) -> tuple[int, int, int]:
        """The sizes of what is read back, newly kept, and neither."""
        blocks = [json.dumps(part) for part in (*body.get("tools", ()), body.get("system"))]
        for message in body["messages"]:
            content = message.get("content")
            parts = content if isinstance(content, list) else [message]
            blocks += [json.dumps([message["role"], part]) for part in parts]
        size = sum(map(len, blocks))
        if body.get("cache_control") != {"type": "ephemeral"}:
            return 0, 0, size
        known = [kept for kept in self._kept if blocks[: len(kept)] == kept]
        read = sum(map(len, max(known, key=len, default=[])))
        self._kept.append(blocks)
        return read, size - read, 0
