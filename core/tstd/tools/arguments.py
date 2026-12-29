"""A tool call's arguments as the model sent them: text that should be JSON (TD-5498)."""

from __future__ import annotations

import json
from typing import Any

from ..clip_text import keep_end, keep_start
from .typed_text import types_text

#: The one key a call's arguments get when they are not a JSON object: the
#: text as it came, for the log and for :func:`raw_problem`.
RAW = "_raw"

#: How much of the text is shown where it broke.
_SHOWN = 60


def parse_arguments(raw: str) -> dict[str, Any]:
    """*raw* as arguments, or under ``_raw`` when it is not a JSON object."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {RAW: raw}
    return parsed if isinstance(parsed, dict) else {RAW: raw}


def raw_problem(name: str, raw: str) -> str:
    """Why *raw*, sent to tool *name*, could not be read, and where it stopped."""
    head = f"The arguments for '{name}'"
    tail = "Nothing was run. Send the call again with the arguments as one JSON object."
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as e:
        # A string left open runs to the end of the text, wherever it started.
        cut = e.msg.startswith("Unterminated string") or e.pos >= len(raw.rstrip())
        if cut:
            where, near = f"they are cut off after {len(raw)} characters", keep_end(raw, _SHOWN)
        else:
            where = f"{e.msg} at character {e.pos + 1} of {len(raw)}"
            near = keep_end(raw[: e.pos], _SHOWN // 2)
            near += keep_start(raw[e.pos :], _SHOWN // 2, "")
        # CU-08: text meant for a password field is not repeated.
        shown = "" if types_text(name) else f", at: {near}"
        return f"{head} are not valid JSON: {where}{shown}\n{tail}"
    kind = {list: "a list", str: "text", type(None): "null", bool: "true or false"}
    return f"{head} must be a JSON object, not {kind.get(type(value), 'a number')}. {tail}"
