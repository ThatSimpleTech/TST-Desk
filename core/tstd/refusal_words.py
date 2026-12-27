"""What a server says about a refusal, without what it quotes (TD-5517).

An error body can hold more than the reason: the reply the model tried to
write (``failed_generation``), the part of the request that did not pass a
check (``input``). That is the chat's text. A sentence in it is no advice
from the server, however much it reads like one.
"""

from __future__ import annotations

import ast
import json
import re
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


_DECODER = json.JSONDecoder()
#: A quoted text, or a brace that is not inside one.
_QUOTE_OR_BRACE = re.compile(r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|[{}]""", re.S)


def own_words(text: str) -> str:
    """*text* with every object in it cut down to the server's own words.

    A gateway writes the error it got into a sentence of its own, so the
    object can stand in the middle, as JSON or the way Python prints it.
    Text that is neither stays as it is.
    """
    parts: list[str] = []
    at = 0
    while (start := text.find("{", at)) >= 0:
        said, end = _object(text, start)
        parts += [text[at:start], *said]
        at = end
    return "\n".join([*parts, text[at:]])


def _object(text: str, start: int) -> tuple[list[str], int]:
    """What the object at *start* says, and where it ends."""
    try:
        value, end = _DECODER.raw_decode(text, start)
        return list(_said(value)), end
    except (ValueError, RecursionError):
        end = _closed(text, start)
    try:
        return list(_said(ast.literal_eval(text[start:end]))), end
    except (ValueError, SyntaxError, RecursionError, MemoryError):
        return [text[start:end]], end


def _closed(text: str, start: int) -> int:
    """Where the brace at *start* closes, or the end of the text."""
    depth = 0
    for piece in _QUOTE_OR_BRACE.finditer(text, start):
        depth += {"{": 1, "}": -1}.get(piece.group(), 0)
        if depth == 0:
            return piece.end()
    return len(text)


def _said(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield own_words(value)
    elif isinstance(value, list):
        for item in value:
            yield from _said(item)
    elif isinstance(value, dict):
        for name in _OWN_FIELDS:
            yield from _said(value.get(name))
