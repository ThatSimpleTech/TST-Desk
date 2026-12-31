"""The APIs a model server can be asked through (TD-5517).

The app speaks Chat Completions, which nearly every server understands.
Some hosted models take tools, or do their best work, only on their host's
own API. A ``Wire`` is one such API: the path, the headers, the request
body, and how its reply reads as the app's own chunks. Retries, timeouts,
Stop and the refusals of single settings stay in ``ProviderClient``, the
same for all of them.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING, Any, Literal, Protocol

from .credit import spent_status

if TYPE_CHECKING:
    from .provider import ChatCompletionRequest, ChatCompletionResponse, StreamChunk

#: Chat Completions, OpenAI's Responses API, Anthropic's Messages API. The
#: words of a model entry's ``api`` key.
ModelApi = Literal["chat", "responses", "messages"]

#: The ``type`` of the one entry on ``ChatMessage.reasoning_details`` that
#: holds an API's own items for the next request. Not OpenRouter's array:
#: only the API, server and model that wrote it get it back.
CARRIED = "carried_items"

#: What the hosts take for the id that ties a tool result to its call.
_CALL_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

#: The status an error sent inside a 200 would have had, by its code or type.
_STATUS = {
    "invalid_prompt": 400,
    "invalid_request_error": 400,
    # Not an error to the API that ends a reply with it, but no answer either.
    "refusal": 400,
    "authentication_error": 401,
    "billing_error": 402,
    "permission_error": 403,
    "not_found_error": 404,
    "request_too_large": 413,
    "insufficient_quota": 429,
    "rate_limit_error": 429,
    "rate_limit_exceeded": 429,
    "api_error": 500,
    "server_error": 500,
    "timeout_error": 504,
    "overloaded_error": 529,
}


class Reader(Protocol):
    """Turns one streamed reply's events into the app's chunks."""

    #: The reply is complete. Nothing after it is read.
    done: bool

    def error(self, raw: str) -> tuple[str, int] | None:
        """The event as ``({"error": ...} JSON, HTTP status)`` when it is an error."""
        ...

    def read(self, raw: str) -> list[StreamChunk] | None:
        """The event's chunks; empty is a sign of life, None is not even that.

        Raises ``ValueError`` for an event that cannot be read.
        """
        ...


class Wire(Protocol):
    """One API: where a request goes, what it says and how the reply reads."""

    path: str

    def headers(self, bearer: dict[str, str]) -> dict[str, str]:
        """The request headers; *bearer* are the ones Chat Completions takes."""
        ...

    def body(
        self, request: ChatCompletionRequest, server: str, *, stream: bool
    ) -> dict[str, Any]: ...

    def error(self, data: object) -> tuple[str, int] | None:
        """``Reader.error`` for a whole reply under a 2xx status."""
        ...

    def whole(
        self, data: dict[str, Any], request: ChatCompletionRequest, server: str
    ) -> ChatCompletionResponse: ...

    def reader(self, request: ChatCompletionRequest, server: str) -> Reader: ...


def wire_for(api: ModelApi) -> Wire:
    # Here, not at the top: each of them builds on provider.py, which asks
    # this module for them.
    from .wire_chat import ChatWire
    from .wire_messages import MessagesWire
    from .wire_responses import ResponsesWire

    wires: dict[ModelApi, type[Wire]] = {
        "chat": ChatWire,
        "responses": ResponsesWire,
        "messages": MessagesWire,
    }
    return wires[api]()


def error_object(data: dict[str, Any]) -> dict[str, Any] | None:
    """The error a reply or an event consists of, None when it is none.

    Most servers send ``{"error": {...}}``. Ollama's own is a plain string,
    and vLLM has long written the fields at the top beside ``"object":
    "error"`` (TD-5573). Without this the first read as an answer with parts
    missing and the second as a stream that said nothing.
    """
    found = data.get("error")
    if isinstance(found, dict):
        return found
    if data.get("object") == "error":
        return data
    if not found:
        return None
    said = data.get("message") or found
    return {"code": data.get("code"), "type": data.get("type"), "message": said}


def error_event(error: dict[str, Any]) -> tuple[str, int]:
    """An error object found inside a 200, with the status it stands for."""
    from .provider import is_context_overflow

    code, kind = error.get("code"), error.get("type")
    text = f"{code or ''} {error.get('message') or ''}"
    if isinstance(code, int) and 400 <= code <= 599:
        status = code
    elif is_context_overflow(400, text):
        status = 400
    elif code in _STATUS or kind in _STATUS:
        status = _STATUS.get(str(code)) or _STATUS[str(kind)]
    else:
        status = spent_status(code, kind, error.get("message")) or (
            400 if str(code).startswith("invalid_") else 502
        )
    return json.dumps({"error": error}), status


def carried(
    api: str, request: ChatCompletionRequest, server: str, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """*items* as the ``reasoning_details`` a message keeps for the next request."""
    return [{"type": CARRIED, "api": api, "server": server, "model": request.model, "items": items}]


def carried_back(
    details: list[dict[str, Any]] | None, api: str, request: ChatCompletionRequest, server: str
) -> list[dict[str, Any]]:
    """What ``carried`` kept, if this request goes to the same model. Else nothing.

    The items are sealed for the model that wrote them; another one, or the
    same one behind another server, refuses them.
    """
    source = {"type": CARRIED, "api": api, "server": server, "model": request.model}
    for entry in details or ():
        if {key: entry.get(key) for key in source} == source:
            return [dict(item) for item in entry.get("items") or ()]
    return []


def call_id(ident: str) -> str:
    """*ident*, or a stand-in for one that the host would refuse.

    Another provider's ids can be longer or carry ``:`` and ``.``. The same
    id always gives the same stand-in, so a call and its result still match.
    """
    if _CALL_ID.fullmatch(ident):
        return ident
    return f"call_{hashlib.sha256(ident.encode()).hexdigest()[:24]}"
