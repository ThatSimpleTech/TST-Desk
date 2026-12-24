"""What a server says about a refusal, without what it quotes (TD-5517).

An error body can hold more than the reason: the reply the model tried to
write (``failed_generation``), the part of the request that did not pass a
check (``input``). That is the chat's text. A sentence in it is no advice
from the server, however much it reads like one.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

#: Where servers put their own words. Any other field may hold the chat's.
_OWN_FIELDS = (
    "error",
    "errors",
    "message",
    "msg",
    "detail",
    "details",
    "description",
    "error_description",
    "reason",
    "hint",
    "suggestion",
    "remedy_hint",
    "metadata",
    "raw",
)


def own_words(text: str) -> str:
    """*text* with every JSON object in it cut down to the server's own words.

    A gateway writes the error it got into a sentence of its own, so the
    object can stand in the middle. Text that is no JSON stays as it is.
    """
    decoder = json.JSONDecoder()
    parts: list[str] = []
    at = 0
    while (start := text.find("{", at)) >= 0:
        try:
            value, end = decoder.raw_decode(text, start)
            said = list(_said(value))
        except (ValueError, RecursionError):
            break
        parts += [text[at:start], *said]
        at = end
    return "\n".join([*parts, text[at:]])


def _said(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield own_words(value)
    elif isinstance(value, list):
        for item in value:
            yield from _said(item)
    elif isinstance(value, dict):
        for name in _OWN_FIELDS:
            yield from _said(value.get(name))
