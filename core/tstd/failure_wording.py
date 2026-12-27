"""How a failed model call is worded in the chat (TD-5462).

The chat says what went wrong from the HTTP status, not from the shape of
the body. A server that is down or overloaded is not refusing anything, so
a 5xx reads "isn't answering" and only a 4xx reads "refused". The
provider's own sentence is kept when its body has one: pulled out of a JSON
body, never the JSON itself.
"""

from __future__ import annotations

import json
from typing import Any

from .credit import QUOTA_EXHAUSTED
from .provider import PROXY_PAGE_LEAD

SERVER_DOWN = "The model server isn't answering."
REFUSED = "The provider refused the request."
BUSY = "The provider is busy or limiting requests."
UNKNOWN = "The provider returned an error."

# Codes ``provider._status_code`` gives an HTTP status. Only these are
# reworded: every other code's message is a sentence TST Desk wrote
# (auth, credits, a timeout, a template refusal) and already says it.
_LEADS: dict[str, str] = {
    "server_error": SERVER_DOWN,
    "bad_gateway": SERVER_DOWN,
    "service_unavailable": SERVER_DOWN,
    "gateway_timeout": SERVER_DOWN,
    "overloaded": SERVER_DOWN,
    "provider_unavailable": SERVER_DOWN,
    "bad_request": REFUSED,
    "forbidden": REFUSED,
    "not_found": REFUSED,
    "request_refused": REFUSED,
    "rate_limited": BUSY,
}

# The message of these is the provider's own sentence, and a card in the window says what
# it means. Where no card is shown, this stands before it.
_SPENT: dict[str, str] = {
    "insufficient_credits": "the account at the provider has no credit left",
    QUOTA_EXHAUSTED: "the quota at the provider is used up",
}

# Where a provider's sentence sits in its error body, most specific first.
# ``{"error": "..."}`` is the plain shape some local servers send.
_SENTENCE_PATHS: tuple[tuple[str, ...], ...] = (
    ("error", "message"),
    ("message",),
    ("detail",),
    ("error",),
    ("msg",),
)
_SENTENCE_MAX_CHARS = 200


def looks_like_raw_upstream(text: str) -> bool:
    """True when *text* is a provider body rather than a sentence we wrote.

    Auth and credit failures are prose and must stay. A JSON object or
    array — or a sentence that has one embedded — is the upstream payload.
    """
    stripped = text.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        return True
    return '{"' in text or '["' in text


def _embedded_json(text: str) -> Any:
    """The first JSON value in *text*, or None."""
    decoder = json.JSONDecoder()
    for start, char in enumerate(text):
        if char not in "{[":
            continue
        try:
            value, _ = decoder.raw_decode(text, start)
        except ValueError:
            continue
        return value
    return None


def _at(data: Any, path: tuple[str, ...]) -> Any:
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _one_line(text: str) -> str:
    line = " ".join(text.split())
    if len(line) > _SENTENCE_MAX_CHARS:
        line = line[: _SENTENCE_MAX_CHARS - 1].rstrip() + "…"
    return line.rstrip(".")


def provider_sentence(message: str) -> str:
    """The provider's own words in *message*, on one line; empty if none.

    A JSON body gives up its message field, never its syntax. Prose is
    kept as it is.
    """
    if not looks_like_raw_upstream(message):
        return _one_line(message)
    data = _embedded_json(message)
    for path in _SENTENCE_PATHS:
        value = _at(data, path)
        if isinstance(value, str) and value.strip() and not looks_like_raw_upstream(value):
            return _one_line(value)
    return ""


def worded_failure(code: str | None, message: str, status: int = 0) -> str | None:
    """The chat's sentence for a failed call, or None to keep *message*.

    A status code's failure leads with what happened (not answering,
    refused, busy) and keeps the provider's sentence and status in
    brackets. Any other code keeps a message TST Desk wrote; a raw body
    under one becomes a plain sentence.
    """
    lead = _LEADS.get(code or "")
    raw = looks_like_raw_upstream(message)
    if lead is None and not raw:
        return None
    if lead is not None and message.startswith(PROXY_PAGE_LEAD):
        # A web page answered, not the provider: that sentence is ours and
        # already names the way out.
        return None
    sentence = provider_sentence(message)
    reason = ": ".join(part for part in (str(status) if status else "", sentence) if part)
    head = lead if lead is not None else UNKNOWN
    return f"{head[:-1]} ({reason})." if reason else head


def why_no_answer(code: str | None, sentence: str) -> str:
    """Why a question of the app's got no answer, where the turn did not fail for it:
    *sentence* is what the chat says of such a failed call."""
    spent = _SPENT.get(code or "")
    return f"{spent}: {sentence}" if spent else sentence
