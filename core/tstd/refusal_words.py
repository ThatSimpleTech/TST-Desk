"""What a server says about a refusal, without what it quotes (TD-5517).

An error body can hold more than the reason: the reply the model tried to
write (``failed_generation``), the part of the request that did not pass a
check (``input``). That is the chat's text. A sentence in it is no advice
from the server, however much it reads like one.

``own_words`` is for reading: all a server says, for the rules that look for
a word in it. ``reason_in`` is for showing: the one sentence that says why the
call failed (TD-5573).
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


#: Where the sentence for a person stands, the one that says most first. A
#: string under ``error`` comes last: beside a sentence it is a code.
_REASON_FIELDS = (
    "message",
    "detail",
    "error_description",
    "errors",
    "msg",
    "description",
    "reason",
    "error",
)

#: LiteLLM appends a failed fallback's error to the original one, which keeps
#: its own status. Only the text before this says why the request failed; a
#: template refusal from a fallback model must not stop the retries a 503 from
#: the primary deserves.
FALLBACK_TAIL = "Error doing the fallback:"

#: Stands for an object in a sentence whose content is not shown.
_LEFT_OUT = "{\u2026}"

#: A web page inside a sentence, to its end: a proxy's answer to the gateway.
_WEB_PAGE = re.compile(r"<(?:!doctype\s+html|html)\b.*", re.I | re.S)

#: What a complaint about the request is about, and how it says so.
_PART = re.compile(r"\b(?:values?|names?|prompts?|content|arguments?)\b", re.I)
_FAULT = re.compile(
    r"\b(?:invalid|malformed|unsupported|unexpected|not\s+(?:allowed|valid|supported|permitted)|"
    r"may\s+not|must|cannot\s+(?:be|contain)|pars(?:e|ed|ing)|block(?:s|ed)|flagged)\b",
    re.I,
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


def complains_of_a_part(text: str) -> bool:
    """True when *text* finds fault with a value, a name, a prompt, content or arguments.

    What such a sentence quotes is the chat's, not the server's.
    """
    return _PART.search(text) is not None and _FAULT.search(text) is not None


def reason_in(body: str) -> str:
    """The sentence in *body* that says why a call failed; "" when it has none.

    *body* is what a server answered, or a sentence that a gateway wrote around
    such an answer, as JSON or the way Python prints it. The sentence comes
    whole and with any key that stands in it: hide keys before cutting it.
    """
    try:
        return _reason(json.loads(body)) if body.lstrip()[:1] in ("{", "[") else _in_prose(body)
    except ValueError:
        pass
    except RecursionError:
        return ""
    try:
        return _in_prose(body)
    except RecursionError:
        return ""


def _reason(value: Any) -> str:
    """The sentence a decoded *value* carries, "" when it has none."""
    if isinstance(value, str):
        return reason_in(value)
    if isinstance(value, list | tuple):
        # What did not pass a check, one by one; Google's error comes in a list.
        return "; ".join(dict.fromkeys(said for item in value if (said := _reason(item))))
    if not isinstance(value, dict):
        return ""
    inner = value.get("error")
    meta = value.get("metadata")
    # A gateway's own ``message`` is often a placeholder; OpenRouter's
    # upstream reason stands in ``metadata.raw``.
    first: list[Any] = [inner] if isinstance(inner, dict | list) else []
    if isinstance(meta, dict):
        first.append(meta.get("raw"))
    for part in (*first, *(value.get(name) for name in _REASON_FIELDS)):
        if said := _reason(part):
            where = _where(value)
            return f"{where}: {said}" if where else said
    return ""


def _where(item: dict[str, Any]) -> str:
    """The part of the request a failed check is about: ``messages.0.name``."""
    path = item.get("loc")
    if not isinstance(path, list | tuple):
        return ""
    return ".".join(str(step) for step in (path[1:] if path[:1] in (["body"], ("body",)) else path))


def _in_prose(text: str) -> str:
    """The reason in a sentence, which can have a server's answer inside it."""
    own, tail, _ = text.partition(FALLBACK_TAIL)
    if tail and own.strip():
        return reason_in(own)
    text = _WEB_PAGE.sub("", text).strip()
    if text.startswith("["):
        value, end = _value_at(text, 0)
        if isinstance(value, list) and end == len(text):
            return _reason(value)
    found: list[dict[Any, Any]] = []
    around: list[str] = []
    at = 0
    while (start := text.find("{", at)) >= 0:
        value, end = _value_at(text, start)
        around.append(text[at:start])
        if isinstance(value, dict) and value:
            found.append(value)
            around.append(_LEFT_OUT)
        elif value is None and re.match(r"\{\s*[\"']", text[start : start + 40]):
            around.append(_LEFT_OUT)  # an object that was cut short
        else:
            around.append(text[start:end])
        at = end
    sentence = "".join([*around, text[at:]])
    quotes = complains_of_a_part(sentence)
    for value in found:
        if (not quotes or "error" in value.values() or "error" in value) and (
            said := _reason(value)
        ):
            return said
    return sentence if re.search(r"\w", sentence) else ""


def _value_at(text: str, start: int) -> tuple[Any, int]:
    """The JSON or Python value at *start*, None when it is neither, and where it ends."""
    try:
        return _DECODER.raw_decode(text, start)
    except (ValueError, RecursionError):
        end = _closed(text, start) if text[start] == "{" else len(text)
    try:
        return ast.literal_eval(text[start:end]), end
    except (ValueError, SyntaxError, RecursionError, MemoryError):
        return None, end


def _object(text: str, start: int) -> tuple[list[str], int]:
    """What the object at *start* says, and where it ends."""
    value, end = _value_at(text, start)
    return [text[start:end]] if value is None else list(_said(value)), end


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
