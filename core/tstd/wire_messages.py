"""Anthropic's Messages API (TD-5526).

Their Chat Completions endpoint has no prompt caching, so a chat with a
Claude model and the person's own key paid full price for its whole history
at every step. The API it is a layer over does.

The model's thinking is sealed and goes back with the calls it led to
(``wires.carried``). Current models also check that nothing before it has
changed: instructions, tools and earlier messages. A chat's start can
change, by a summary for one, and thinking sent back after that is refused
with a 400. So a digest of what came before is kept with the thinking, and
without a match it stays behind.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .config import merge_extra_body
from .provider import (
    CACHE_CONTROL,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Delta,
    DeltaToolCall,
    MessageContent,
    StreamChunk,
    ToolCall,
    ToolDefinition,
    Usage,
    content_as_text,
    folded,
)
from .wires import Reader, call_id, carried, carried_back, error_event, error_object

#: The version every server with this API knows. The one after it refuses
#: ``temperature`` for the older models that still take it.
API_VERSION = "2023-06-01"
#: Between two text blocks of one reply, and two thoughts.
_GAP = "\n\n"
_FINISH = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "tool_use": "tool_calls",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
}
#: What seals each kind of thinking block. One cut off before it has none.
_SEAL = {"thinking": "signature", "redacted_thinking": "data"}


class MessagesWire:
    path = "/messages"

    def headers(self, bearer: dict[str, str]) -> dict[str, str]:
        return {**bearer, "anthropic-version": API_VERSION}

    def body(self, request: ChatCompletionRequest, server: str, *, stream: bool) -> dict[str, Any]:
        said, _digest = _conversation(request, server)
        body: dict[str, Any] = {"model": request.model, **said}
        if stream:
            body["stream"] = True
        for name, value in (
            ("max_tokens", request.max_tokens),
            ("temperature", request.temperature),
            ("top_p", request.top_p),
            ("stop_sequences", request.stop),
        ):
            if value is not None:
                body[name] = value
        extras = dict(request.extra_body or {})
        effort = extras.pop("reasoning_effort", None)
        if effort is not None:
            extras = merge_extra_body({"output_config": {"effort": effort}}, extras)
        if request.cache_prompt:
            extras.setdefault("cache_control", dict(CACHE_CONTROL))
        # As on Chat Completions, extra fields only fill in.
        return {**extras, **body}

    def error(self, data: object) -> tuple[str, int] | None:
        return _error(data, data) if isinstance(data, dict) else None

    def whole(
        self, data: dict[str, Any], request: ChatCompletionRequest, server: str
    ) -> ChatCompletionResponse:
        chunks = _MessagesReader(request, server).all_of(data)
        return folded(chunks, str(data.get("model") or request.model))

    def reader(self, request: ChatCompletionRequest, server: str) -> Reader:
        return _MessagesReader(request, server)


# ── The request ──────────────────────────────────────────────────────────


def _conversation(request: ChatCompletionRequest, server: str) -> tuple[dict[str, Any], str]:
    """What the model is told, and a digest of it for the thinking it answers with."""
    messages = request.sent_messages()
    said: dict[str, Any] = {}
    if messages and messages[0].role == "system":
        system = content_as_text(messages.pop(0).content)
        if system.strip():
            said["system"] = system
    if request.tools:
        said["tools"] = [_tool(tool) for tool in request.tools if tool.function is not None]
    so_far = hashlib.sha256(json.dumps(said).encode())
    # Older models want the thinking of a running turn back whatever has
    # changed. They do not compare, and are the ones that take "enabled".
    thinking = (request.extra_body or {}).get("thinking")
    always = isinstance(thinking, dict) and thinking.get("type") == "enabled"

    out: list[dict[str, Any]] = []
    digested = 0
    for message in messages:
        if message.role != "assistant":
            blocks = _result(message) if message.role == "tool" else _content(message.content)
            if blocks and out and out[-1]["role"] == "user":
                # The results of one reply's calls have to share a message.
                out[-1]["content"] += blocks
            elif blocks:
                out.append({"role": "user", "content": blocks})
            continue
        if not message.tool_calls and not content_as_text(message.content).strip():
            continue  # an empty message is refused
        for entry in out[digested:]:
            so_far.update(json.dumps(entry).encode())
        digested = len(out)
        kept = carried_back(message.reasoning_details, "messages", request, server)
        content = _assistant_blocks(message, kept, so_far.hexdigest(), always=always)
        out.append({"role": "assistant", "content": content})
    for entry in out[digested:]:
        so_far.update(json.dumps(entry).encode())
    return {**said, "messages": out}, so_far.hexdigest()


def _tool(tool: ToolDefinition) -> dict[str, Any]:
    assert tool.function is not None
    return {
        "name": tool.function.name,
        "description": tool.function.description,
        "input_schema": {"type": "object", "properties": {}, **tool.function.parameters},
    }


def _result(message: ChatMessage) -> list[dict[str, Any]]:
    block = {"type": "tool_result", "tool_use_id": call_id(message.tool_call_id or "")}
    text = content_as_text(message.content)
    return [{**block, "content": text} if text.strip() else block]


def _content(content: MessageContent | None) -> list[dict[str, Any]]:
    if not isinstance(content, list):
        return _text(content or "")
    blocks: list[dict[str, Any]] = []
    for part in content:
        if part.get("type") == "text":
            blocks += _text(part.get("text") or "")
        elif part.get("type") == "image_url":
            blocks.append({"type": "image", "source": _source(part["image_url"]["url"])})
        else:
            blocks.append(part)
    return blocks


def _text(text: str) -> list[dict[str, Any]]:
    # A block of nothing but white space is refused.
    return [{"type": "text", "text": text}] if text.strip() else []


def _source(url: str) -> dict[str, Any]:
    head, found, data = url.partition(";base64,")
    if not found or not head.startswith("data:"):
        return {"type": "url", "url": url}
    return {"type": "base64", "media_type": head.removeprefix("data:"), "data": data}


def _assistant_blocks(
    message: ChatMessage, kept: list[dict[str, Any]], digest: str, *, always: bool
) -> list[dict[str, Any]]:
    """An assistant message as the blocks it came in, or without its thinking.

    The words and the arguments are the message's own, since the app may
    have changed them; *kept* gives the order and the thinking.
    """
    text = content_as_text(message.content)
    calls = [call for call in message.tool_calls or () if call.function is not None]
    plain = [*_text(text), *map(_called, calls)]
    thoughts = [block for block in kept if block["type"] in _SEAL]
    if not thoughts or not (always or kept[0].get("digest") == digest):
        return plain
    ids = [block["id"] for block in kept if block["type"] == "tool_use"]
    if kept[0].get("text") != _digest(text) or ids != [call.id for call in calls]:
        # Not the reply that came. Thinking leads where it has to be sent.
        return [*thoughts, *plain] if always else plain
    by_id = {call.id: call for call in calls}
    blocks: list[dict[str, Any]] = []
    for block in kept:
        if block["type"] == "text":
            blocks += _text(text[: block["length"]])
            text = text[block["length"] + len(_GAP) :]
        elif block["type"] == "tool_use":
            blocks.append(_called(by_id[block["id"]]))
        elif block["type"] in _SEAL:
            blocks.append(block)
    return blocks


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _called(call: ToolCall) -> dict[str, Any]:
    assert call.function is not None
    arguments = call.function.arguments
    try:
        given = json.loads(arguments or "{}")
    except ValueError:
        given = None
    if not isinstance(given, dict):
        # The API takes an object only, and the model has to see its mistake.
        given = {"INVALID_JSON": arguments}
    return {
        "type": "tool_use",
        "id": call_id(call.id),
        "name": call.function.name,
        "input": given,
    }


# ── The reply ────────────────────────────────────────────────────────────


def _error(event: dict[str, Any], ending: Any) -> tuple[str, int] | None:
    """The error in *event*, or the refusal that *ending* reports.

    A refused reply arrives as a finished one. What there is of it is not
    an answer, and a call in it is not to be run.
    """
    if (found := error_object(event)) is not None:
        return error_event(found)
    if not isinstance(ending, dict) or ending.get("stop_reason") != "refusal":
        return None
    why = (ending.get("stop_details") or {}).get("explanation")
    return error_event({"type": "refusal", "message": why or "The model declined this request."})


class _MessagesReader:
    """One reply. Blocks are told apart by their place in its content."""

    def __init__(self, request: ChatCompletionRequest, server: str) -> None:
        self.done = False
        self._request = request
        self._server = server
        self._id = ""
        self._blocks: dict[int, dict[str, Any]] = {}
        # What was handed on so far, by block: text, or arguments.
        self._said: dict[int, str] = {}
        self._calls: dict[int, str] = {}
        self._thought: int | None = None
        self._stop: str | None = None
        self._usage: dict[str, Any] = {}

    def error(self, raw: str) -> tuple[str, int] | None:
        if '"error"' not in raw and '"refusal"' not in raw:
            return None
        try:
            event = json.loads(raw)
        except ValueError:
            return None  # ``read`` says so
        return _error(event, event.get("delta")) if isinstance(event, dict) else None

    def read(self, raw: str) -> list[StreamChunk] | None:
        if not raw.strip():
            return None
        event = json.loads(raw)
        kind = event.get("type") if isinstance(event, dict) else None
        if not isinstance(kind, str):
            return None
        index = event.get("index", 0)
        if kind == "message_start":
            message = event.get("message") or {}
            self._id = message.get("id") or self._id
            self._count(message.get("usage"))
        elif kind == "content_block_start":
            return self._open(index, event.get("content_block") or {})
        elif kind == "content_block_delta":
            return self._add(index, event.get("delta") or {})
        elif kind == "content_block_stop":
            return self._close(index)
        elif kind == "message_delta":
            self._stop = (event.get("delta") or {}).get("stop_reason") or self._stop
            self._count(event.get("usage"))
        elif kind == "message_stop":
            return self._end()
        return []

    def all_of(self, message: dict[str, Any]) -> list[StreamChunk]:
        """A reply that came whole, as the chunks a streamed one gives."""
        self._id = message.get("id") or ""
        self._stop = message.get("stop_reason")
        self._count(message.get("usage"))
        chunks: list[StreamChunk] = []
        for index, block in enumerate(message.get("content") or ()):
            chunks += [*self._open(index, block), *self._close(index)]
        return [*chunks, *self._end()]

    def _count(self, usage: Any) -> None:
        # The later figures are totals, and leave out what has not changed.
        if isinstance(usage, dict):
            self._usage |= {name: value for name, value in usage.items() if value is not None}

    def _open(self, index: int, block: dict[str, Any]) -> list[StreamChunk]:
        self._blocks[index] = dict(block)
        if block.get("type") == "tool_use":
            self._calls[index] = ""
            return [self._call_chunk(index, id=block.get("id"), function_name=block.get("name"))]
        if block.get("type") == "thinking":
            return self._think(index, block.get("thinking") or "")
        return self._say(index, block.get("text") or "")

    def _add(self, index: int, delta: dict[str, Any]) -> list[StreamChunk]:
        block = self._blocks.setdefault(index, {})
        kind = delta.get("type")
        if kind == "text_delta":
            return self._say(index, delta.get("text") or "")
        if kind == "input_json_delta":
            return self._argue(index, delta.get("partial_json") or "")
        if kind == "thinking_delta":
            text = delta.get("thinking") or ""
            block["thinking"] = block.get("thinking", "") + text
            return self._think(index, text)
        if kind == "signature_delta":
            block["signature"] = block.get("signature", "") + (delta.get("signature") or "")
        return []

    def _close(self, index: int) -> list[StreamChunk]:
        if self._calls.get(index) != "":
            return []
        # A call without arguments streams none, and a whole reply never does.
        return self._argue(index, json.dumps(self._blocks[index].get("input") or {}))

    def _say(self, index: int, text: str) -> list[StreamChunk]:
        if not text:
            return []
        gap = _GAP if self._said and index not in self._said else ""
        self._said[index] = self._said.get(index, "") + text
        return [self._chunk(Delta(content=gap + text))]

    def _think(self, index: int, text: str) -> list[StreamChunk]:
        if not text:
            return []
        gap = _GAP if self._thought not in (None, index) else ""
        self._thought = index
        return [self._chunk(Delta(reasoning=gap + text))]

    def _argue(self, index: int, arguments: str) -> list[StreamChunk]:
        if not arguments:
            return []
        self._calls[index] = self._calls.get(index, "") + arguments
        return [self._call_chunk(index, function_arguments=arguments)]

    def _call_chunk(self, index: int, **fields: str | None) -> StreamChunk:
        return self._chunk(Delta(tool_calls=[DeltaToolCall(index=index, **fields)]))

    def _chunk(self, delta: Delta) -> StreamChunk:
        return StreamChunk(id=self._id, delta=delta)

    def _end(self) -> list[StreamChunk]:
        self.done = True
        ending = _FINISH.get(self._stop, self._stop) if self._stop else "stop"
        return [
            StreamChunk(
                id=self._id,
                delta=Delta(reasoning_details=self._kept()),
                finish_reason=ending,
                usage=_usage(self._usage),
            )
        ]

    def _kept(self) -> list[dict[str, Any]] | None:
        """The reply's blocks for the next request, when it has thinking in it."""
        kept: list[dict[str, Any]] = []
        for index, block in sorted(self._blocks.items()):
            kind = block.get("type")
            if kind in _SEAL and block.get(_SEAL[kind]):
                kept.append(block)
            elif kind == "tool_use":
                kept.append({"type": kind, "id": block.get("id")})
            elif index in self._said:
                kept.append({"type": "text", "length": len(self._said[index])})
        if not any(block["type"] in _SEAL for block in kept):
            return None
        _said, digest = _conversation(self._request, self._server)
        text = _GAP.join(said for _index, said in sorted(self._said.items()))
        before = {"type": "before", "digest": digest, "text": _digest(text)}
        return carried("messages", self._request, self._server, [before, *kept])


def _usage(data: dict[str, Any]) -> Usage | None:
    if not data:
        return None
    # ``input_tokens`` leaves out what the cache was read or written for.
    read = data.get("cache_read_input_tokens")
    written = data.get("cache_creation_input_tokens")
    prompt = data.get("input_tokens", 0) + (read or 0) + (written or 0)
    completion = data.get("output_tokens", 0)
    return Usage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        cached_prompt_tokens=read,
        total_tokens=prompt + completion,
        cache_write_tokens=written,
    )
