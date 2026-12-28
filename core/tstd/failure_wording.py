"""How a failed model call is worded in the chat (TD-5462).

The chat says what went wrong from the HTTP status, not from the shape of
the body. A server that is down or overloaded is not refusing anything, so
a 5xx reads "isn't answering" and only a 4xx reads "refused". The
provider's own sentence is kept when its body has one: pulled out of a JSON
body, never the JSON itself (``refusal_words.reason_in``).
"""

from __future__ import annotations

import re

from .credit import QUOTA_EXHAUSTED
from .logging import redact_secrets
from .provider import PROXY_PAGE_LEAD, no_reason_message
from .refusal_words import reason_in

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

_SENTENCE_MAX_CHARS = 200

# A JSON body, or a sentence with an object in it. A list of plain values in
# a sentence ('must be one of ["low", "high"]') is part of the sentence.
_RAW = re.compile(r'^\s*(?:\{|\[\s*["\[\]{])|\{\s*"')


def _one_line(text: str) -> str:
    # Keys first: one that the cut goes through is no longer known as one.
    line = " ".join(redact_secrets(text).split())
    if len(line) > _SENTENCE_MAX_CHARS:
        line = line[: _SENTENCE_MAX_CHARS - 1].rstrip() + "…"
    return line.rstrip(".")


def provider_sentence(message: str) -> str:
    """The provider's own words in *message*, on one line; empty if none.

    A JSON body gives up its message field, never its syntax. Prose is
    kept as it is. No key stands in it.
    """
    return _one_line(reason_in(message))


def worded_failure(code: str | None, message: str, status: int = 0) -> str | None:
    """The chat's sentence for a failed call, or None to keep *message*.

    A status code's failure leads with what happened (not answering,
    refused, busy) and keeps the provider's sentence and status in
    brackets. Any other code keeps a message TST Desk wrote; a raw body
    under one becomes a plain sentence.
    """
    lead = _LEADS.get(code or "")
    silent = message == no_reason_message(status)
    if lead is None and not silent and _RAW.search(message) is None:
        return None
    if lead is not None and message.startswith(PROXY_PAGE_LEAD):
        # A web page answered, not the provider: that sentence is ours and
        # already names the way out.
        return None
    sentence = "" if silent else provider_sentence(message)
    reason = ": ".join(part for part in (str(status) if status else "", sentence) if part)
    head = lead if lead is not None else UNKNOWN
    return f"{head[:-1]} ({reason})." if reason else head


def why_no_answer(code: str | None, sentence: str) -> str:
    """Why a question of the app's got no answer, where the turn did not fail for it:
    *sentence* is what the chat says of such a failed call."""
    spent = _SPENT.get(code or "")
    return f"{spent}: {sentence}" if spent else sentence
