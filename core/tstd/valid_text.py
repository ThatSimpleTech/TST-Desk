"""Text that every part can carry on (TD-5569).

JSON can spell half of a character pair (``"\\ud83d"``, an emoji cut in two),
and a file name that is not UTF-8 is read as such halves too. Python keeps
them in a ``str``, but no UTF-8 text can hold one: the first part that writes
such a text to a file, a socket or a model fails. One in a chat message left
the chat without an answer for good. So text is made valid where it comes in.
"""

from __future__ import annotations

import json
import re
from collections.abc import Hashable, Mapping, Sequence
from typing import Any

#: What stands for a character that cannot be read.
UNREADABLE = "\ufffd"

#: An escape in JSON text: a whole pair, half of one, or any other.
_ESCAPE = re.compile(
    r"\\(?:u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}"
    r"|(?P<half>u[dD][89a-fA-F][0-9a-fA-F]{2})|.)",
    re.DOTALL,
)


def valid_text(value: str) -> str:
    """*value* so that it encodes as UTF-8: two halves of a pair that stand side
    by side become their character, any other half U+FFFD."""
    if value.isascii():
        return value
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return value


def valid_structure(value: Any) -> Any:
    """:func:`valid_text` for every string of a JSON-able structure, keys too."""
    if isinstance(value, str):
        return valid_text(value)
    if isinstance(value, Mapping):
        return {valid_structure(k): valid_structure(v) for k, v in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        return [valid_structure(item) for item in value]
    return value


def valid_json_text(raw: str) -> str:
    """JSON text whose strings all read as valid text: an escape that spells half
    a pair becomes U+FFFD's. The rest stays as it is, letter for letter."""

    def whole(escape: re.Match[str]) -> str:
        return "\\ufffd" if escape["half"] else escape[0]

    raw = valid_text(raw)
    return _ESCAPE.sub(whole, raw) if "\\ud" in raw or "\\uD" in raw else raw


def valid_json(raw: str) -> Any:
    """``json.loads`` whose strings are all valid text. Raises what that raises."""
    return json.loads(valid_json_text(raw))


class TextPieces:
    """Texts that come in pieces: a pair cut between two of them stays whole."""

    def __init__(self) -> None:
        self._half: dict[Hashable, str] = {}

    def add(self, text_id: Hashable, piece: str) -> str:
        """*piece* as valid text. A first half at its end waits for the next piece."""
        piece = self._half.pop(text_id, "") + piece
        if piece and "\ud800" <= piece[-1] <= "\udbff":
            self._half[text_id] = piece[-1]
            piece = piece[:-1]
        return valid_text(piece)

    def end(self, text_id: Hashable) -> str:
        """What is left when the text is over: U+FFFD for a half that waits."""
        return UNREADABLE if self._half.pop(text_id, None) else ""
