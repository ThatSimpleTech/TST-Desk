"""Chat Completions, the API nearly every model server speaks.

The reading itself is in ``ProviderClient``; this puts it in the shape the
other APIs have (``wires.Wire``).
"""

from __future__ import annotations

import json
from typing import Any

from .provider import ChatCompletionRequest, ChatCompletionResponse, ProviderClient, StreamChunk
from .wires import Reader


class ChatWire:
    path = "/chat/completions"

    def headers(self, bearer: dict[str, str], api_key: str | None) -> dict[str, str]:
        return bearer

    def body(self, request: ChatCompletionRequest, server: str, *, stream: bool) -> dict[str, Any]:
        body = request.to_dict()
        body.pop("stream", None)
        body.pop("stream_options", None)
        if stream:
            body["stream"] = True
            body["stream_options"] = {"include_usage": True}
        return body

    def error(self, data: object) -> tuple[str, int] | None:
        status = ProviderClient._error_envelope_status(data)
        return None if status is None else (json.dumps(data), status)

    def whole(
        self, data: dict[str, Any], request: ChatCompletionRequest, server: str
    ) -> ChatCompletionResponse:
        return ChatCompletionResponse.from_api_dict(data)

    def reader(self, request: ChatCompletionRequest, server: str) -> Reader:
        return _ChatReader()


class _ChatReader:
    # ``[DONE]`` ends this one, which the client looks for itself.
    done = False

    def error(self, raw: str) -> tuple[str, int] | None:
        return ProviderClient._inband_error(raw)

    def read(self, raw: str) -> list[StreamChunk] | None:
        chunk = ProviderClient._parse_stream_chunk(raw)
        return None if chunk is None else [chunk]
