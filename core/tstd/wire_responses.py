"""OpenAI's Responses API (TD-5517).

OpenAI's current models refuse function tools on Chat Completions and point
here. Nothing is kept on the server (``store: false``), so every request
carries the whole conversation, and a reasoning model's reasoning items go
back with the calls they led to, in the order they came. The docs require
that for stateless use, and the items are sealed: they are kept as they
arrived (``wires.carried``) and never shown.
"""

from __future__ import annotations

import json
from typing import Any

from .config import merge_extra_body
from .provider import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Delta,
    DeltaToolCall,
    FunctionCall,
    MessageContent,
    StreamChunk,
    ToolCall,
    Usage,
    content_as_text,
    reported_cost,
)
from .wires import Reader, call_id, carried, carried_back, error_event

#: The API refuses a lower ``max_output_tokens``.
MIN_OUTPUT_TOKENS = 16
#: Between two messages of one reply, and two parts of one summary.
_GAP = "\n\n"
_FINISH = {"max_output_tokens": "length"}


class ResponsesWire:
    path = "/responses"

    def headers(self, bearer: dict[str, str], api_key: str | None) -> dict[str, str]:
        return bearer

    def body(self, request: ChatCompletionRequest, server: str, *, stream: bool) -> dict[str, Any]:
        messages = request.sent_messages()
        body: dict[str, Any] = {"model": request.model}
        if messages and messages[0].role == "system":
            body["instructions"] = content_as_text(messages.pop(0).content)
        body["input"] = [
            item for message in messages for item in _input_items(message, request, server)
        ]
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "name": tool.function.name,
                    "description": tool.function.description,
                    "parameters": tool.function.parameters,
                    # Left out, the API tries to hold calls to the schema
                    # exactly, which most of the tools' schemas do not allow.
                    "strict": False,
                }
                for tool in request.tools
                if tool.function is not None
            ]
            body["tool_choice"] = "auto"
        if stream:
            body["stream"] = True
        if request.max_tokens is not None:
            body["max_output_tokens"] = max(MIN_OUTPUT_TOKENS, request.max_tokens)
        for name, value in (
            ("temperature", request.temperature),
            ("top_p", request.top_p),
            ("stop", request.stop),
        ):
            if value is not None:
                body[name] = value
        extras = dict(request.extra_body or {})
        effort = extras.pop("reasoning_effort", None)
        if effort is not None:
            extras = merge_extra_body({"reasoning": {"effort": effort}}, extras)
        # As on Chat Completions, extra fields only fill in.
        return {"store": False, **extras, **body}

    def error(self, data: object) -> tuple[str, int] | None:
        error = data.get("error") if isinstance(data, dict) else None
        return error_event(error) if isinstance(error, dict) else None

    def whole(
        self, data: dict[str, Any], request: ChatCompletionRequest, server: str
    ) -> ChatCompletionResponse:
        chunks = _ResponsesReader(request, server).finish(data)
        parts = [part for chunk in chunks for part in chunk.delta.tool_calls or ()]
        last = chunks[-1]
        return ChatCompletionResponse(
            id=last.id,
            model=str(data.get("model") or request.model),
            message=ChatMessage(
                role="assistant",
                content="".join(chunk.delta.content or "" for chunk in chunks) or None,
                tool_calls=[
                    ToolCall(
                        id=part.id or "",
                        function=FunctionCall(
                            name=part.function_name or "", arguments=part.function_arguments or ""
                        ),
                    )
                    for part in parts
                ]
                or None,
                reasoning_details=last.delta.reasoning_details,
            ),
            finish_reason=last.finish_reason,
            usage=last.usage,
        )

    def reader(self, request: ChatCompletionRequest, server: str) -> Reader:
        return _ResponsesReader(request, server)


# ── The request ──────────────────────────────────────────────────────────


def _input_items(
    message: ChatMessage, request: ChatCompletionRequest, server: str
) -> list[dict[str, Any]]:
    if message.role == "tool":
        return [
            {
                "type": "function_call_output",
                "call_id": call_id(message.tool_call_id or ""),
                "output": content_as_text(message.content),
            }
        ]
    if message.role == "assistant":
        kept = carried_back(message.reasoning_details, "responses", request, server)
        return _assistant_items(message, kept)
    return [{"type": "message", "role": message.role, "content": _content(message.content)}]


def _content(content: MessageContent | None) -> str | list[dict[str, Any]]:
    if not isinstance(content, list):
        return content or ""
    parts: list[dict[str, Any]] = []
    for part in content:
        if part.get("type") == "text":
            parts.append({"type": "input_text", "text": part.get("text", "")})
        elif part.get("type") == "image_url":
            image = part["image_url"]
            detail = {"detail": image["detail"]} if "detail" in image else {}
            parts.append({"type": "input_image", "image_url": image["url"], **detail})
        else:
            parts.append(part)
    return parts


def _assistant_items(message: ChatMessage, kept: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """An assistant message as the items it came in, or as plain ones.

    The words and the arguments are the message's own, since the app may
    have changed them; *kept* gives the order, the reasoning and each
    message's ``phase``.
    """
    text = content_as_text(message.content)
    calls = {call.id: call for call in message.tool_calls or () if call.function is not None}
    lengths = [item["length"] for item in kept if item["type"] == "message"]
    if lengths and sum(lengths) + len(_GAP) * (len(lengths) - 1) != len(text):
        # Not the words that came: one message holds what there is now.
        first = next(item for item in kept if item["type"] == "message")
        kept = [item for item in kept if item["type"] != "message" or item is first]
        first["length"] = len(text)
        first.pop("phase", None)
    items: list[dict[str, Any]] = []
    for item in kept:
        if item["type"] == "message":
            part, text = text[: item["length"]], text[item["length"] + len(_GAP) :]
            if part:
                phase = {"phase": item["phase"]} if "phase" in item else {}
                items.append(_said(part, **phase))
        elif item["type"] == "function_call":
            call = calls.pop(item["call_id"], None)
            if call is not None:
                items.append(_called(call))
        else:
            items.append(item)
    if text:
        items.append(_said(text))
    items.extend(_called(call) for call in calls.values())
    # A reasoning item is refused without the item it led to.
    while items and items[-1]["type"] == "reasoning":
        items.pop()
    return items


def _said(text: str, **phase: str) -> dict[str, Any]:
    return {"type": "message", "role": "assistant", "content": text, **phase}


def _called(call: ToolCall) -> dict[str, Any]:
    assert call.function is not None
    return {
        "type": "function_call",
        "call_id": call_id(call.id),
        "name": call.function.name,
        "arguments": call.function.arguments,
    }


# ── The reply ────────────────────────────────────────────────────────────


class _ResponsesReader:
    """One reply. Items are told apart by their place in the output."""

    def __init__(self, request: ChatCompletionRequest, server: str) -> None:
        self.done = False
        self._request = request
        self._server = server
        self._id = ""
        self._items: dict[int, dict[str, Any]] = {}
        # What was handed on so far, by output index: text, or arguments.
        self._text: dict[int, str] = {}
        self._calls: dict[int, str] = {}
        self._thought: tuple[Any, Any] | None = None

    def error(self, raw: str) -> tuple[str, int] | None:
        if '"error"' not in raw:
            return None
        try:
            event = json.loads(raw)
        except ValueError:
            return None  # ``read`` says so
        if not isinstance(event, dict):
            return None
        if event.get("type") == "error" and not isinstance(event.get("error"), dict):
            return error_event({k: event.get(k) for k in ("code", "message", "param")})
        response = event.get("response")
        # A gateway's own error has the shape it has on Chat Completions.
        found = event.get("error") or (isinstance(response, dict) and response.get("error"))
        return error_event(found) if isinstance(found, dict) else None

    def read(self, raw: str) -> list[StreamChunk] | None:
        if not raw.strip():
            return None
        event = json.loads(raw)
        kind = event.get("type") if isinstance(event, dict) else None
        if not isinstance(kind, str) or not kind.startswith("response."):
            return None
        index = event.get("output_index", 0)
        if isinstance(event.get("response"), dict):
            self._id = event["response"].get("id") or self._id
        if kind in ("response.output_text.delta", "response.refusal.delta"):
            return self._say(index, event.get("delta") or "")
        if kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
            return self._think(index, event)
        if kind == "response.output_item.added" and event["item"].get("type") == "function_call":
            return self._call(index, event["item"])
        if kind == "response.function_call_arguments.delta":
            return self._argue(index, event.get("delta") or "")
        if kind == "response.output_item.done":
            return self._item(index, event["item"])
        if kind in ("response.completed", "response.incomplete"):
            return self.finish(event["response"])
        return []

    def finish(self, response: dict[str, Any]) -> list[StreamChunk]:
        """The end of the reply, with whatever of it no event has brought."""
        self.done = True
        self._id = response.get("id") or self._id
        chunks: list[StreamChunk] = []
        for index, item in enumerate(response.get("output") or ()):
            if index not in self._items:
                chunks += self._item(index, item)
        reason = (response.get("incomplete_details") or {}).get("reason")
        ending = "tool_calls" if self._calls else "stop"
        finish = _FINISH.get(reason, reason) if reason else ending
        chunks.append(
            StreamChunk(
                id=self._id,
                delta=Delta(reasoning_details=self._kept()),
                finish_reason=finish,
                usage=_usage(response.get("usage")),
            )
        )
        return chunks

    def _item(self, index: int, item: dict[str, Any]) -> list[StreamChunk]:
        """A finished item, handing on what its deltas did not."""
        self._items[index] = item
        if item.get("type") == "function_call":
            if index not in self._calls:
                return self._call(index, item)
            arguments = item.get("arguments") or ""
            return self._argue(index, arguments[len(self._calls[index]) :])
        if item.get("type") == "message" and index not in self._text:
            parts = item.get("content") or ()
            return self._say(
                index, "".join(part.get("text") or part.get("refusal") or "" for part in parts)
            )
        return []

    def _say(self, index: int, text: str) -> list[StreamChunk]:
        if not text:
            return []
        gap = _GAP if self._text and index not in self._text else ""
        self._text[index] = self._text.get(index, "") + text
        return [self._chunk(Delta(content=gap + text))]

    def _think(self, index: int, event: dict[str, Any]) -> list[StreamChunk]:
        text = event.get("delta") or ""
        if not text:
            return []
        part = (index, event.get("summary_index", event.get("content_index")))
        gap = _GAP if self._thought not in (None, part) else ""
        self._thought = part
        return [self._chunk(Delta(reasoning=gap + text))]

    def _call(self, index: int, item: dict[str, Any]) -> list[StreamChunk]:
        self._calls[index] = item.get("arguments") or ""
        return [
            self._call_chunk(
                index,
                id=item.get("call_id"),
                function_name=item.get("name"),
                function_arguments=self._calls[index],
            )
        ]

    def _argue(self, index: int, arguments: str) -> list[StreamChunk]:
        if not arguments:
            return []
        self._calls[index] = self._calls.get(index, "") + arguments
        return [self._call_chunk(index, function_arguments=arguments)]

    def _call_chunk(self, index: int, **fields: str | None) -> StreamChunk:
        return self._chunk(Delta(tool_calls=[DeltaToolCall(index=index, **fields)]))

    def _chunk(self, delta: Delta) -> StreamChunk:
        return StreamChunk(id=self._id, delta=delta)

    def _kept(self) -> list[dict[str, Any]] | None:
        """What the next request has to say in the API's own words, if anything."""
        kept: list[dict[str, Any]] = []
        for index, item in sorted(self._items.items()):
            kind = item.get("type")
            if kind == "reasoning" and (item.get("encrypted_content") or item.get("content")):
                # Without either there is only an id, of something not stored.
                kept.append(item)
            elif kind == "function_call":
                kept.append({"type": kind, "call_id": item.get("call_id")})
            elif kind == "message" and index in self._text:
                phase = {"phase": item["phase"]} if item.get("phase") else {}
                kept.append({"type": kind, "length": len(self._text[index]), **phase})
        if not any(item["type"] == "reasoning" or "phase" in item for item in kept):
            return None
        return carried("responses", self._request, self._server, kept)


def _usage(data: Any) -> Usage | None:
    if not isinstance(data, dict):
        return None
    details = data.get("input_tokens_details") or {}
    return Usage(
        prompt_tokens=data.get("input_tokens", 0),
        completion_tokens=data.get("output_tokens", 0),
        cached_prompt_tokens=details.get("cached_tokens"),
        total_tokens=data.get("total_tokens", 0),
        cache_write_tokens=details.get("cache_write_tokens"),
        reported_cost=reported_cost(data.get("cost")),
    )
