"""Why a form was refused, field by field, in plain words (TD-5537).

A validation message names a Python type and quotes what was typed, which may
be a password. The window needs neither: it puts a short reason beside the
field the person filled in.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError


def sentence(words: str) -> str:
    """*words* with a capital letter first."""
    return words[:1].upper() + words[1:]


def field_reasons(error: ValidationError, *, under: int = 0) -> dict[str, str]:
    """``{field: reason}`` for *error*, the first reason of each field.

    *under* skips the leading parts of each location: a client message is
    validated as one of many types, so its errors start with the type.
    """
    reasons: dict[str, str] = {}
    for item in error.errors(include_url=False, include_input=False):
        location = item["loc"][under:]
        if location:
            reasons.setdefault(
                str(location[0]), _reason(item["type"], item["msg"], item.get("ctx") or {})
            )
    return reasons


def all_reasons(error: ValidationError) -> str:
    """Every reason in one line, those about no single field included."""
    items = error.errors(include_url=False, include_input=False)
    return " ".join(_reason(i["type"], i["msg"], i.get("ctx") or {}) for i in items)


def _reason(kind: str, message: str, limits: Mapping[str, Any]) -> str:
    match kind:
        case "string_too_short" if limits["min_length"] == 1:
            return "This can't be blank."
        case "string_too_long":
            return f"Use at most {limits['max_length']} characters."
        case "greater_than_equal":
            return f"Must be {limits['ge']} or more."
        case "less_than_equal":
            return f"Must be {limits['le']} or less."
        case "int_parsing" | "int_type" | "int_from_float":
            return "Must be a whole number."
        case "float_parsing" | "float_type":
            return "Must be a number."
    words = message.removeprefix("Value error, ").replace("Input should be", "Must be", 1)
    return sentence(words)
