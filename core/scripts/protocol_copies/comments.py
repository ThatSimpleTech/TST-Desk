"""``#:`` comments and docstrings, and the tags a ``#:`` comment may carry (TD-5566)."""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass, field

CLASS_TAGS = {"guide", "always", "omits", "local", "own", "name", "window", "shapes", "reply"}
FIELD_TAGS = {"name", "values", "notnull"}
_TAG = re.compile(r"^@([a-z]+)\b ?(.*)$")
_ROLE = re.compile(r":[a-z:]+:`~?([^`]+)`")
_BULLET = re.compile(r"^\s*(?:[-*]|\d+\.) ")


@dataclass(frozen=True)
class Comment:
    """A ``#:`` block: its text, and its tags."""

    text: str = ""
    tags: dict[str, str] = field(default_factory=dict)


def comment_above(lines: list[str], lineno: int, allowed: set[str], where: str) -> Comment:
    """Read the ``#:`` block that ends on the line above *lineno* (from 1)."""
    block: list[str] = []
    index = lineno - 2
    while index >= 0 and lines[index].strip().startswith("#:"):
        block.insert(0, lines[index].strip()[2:].removeprefix(" "))
        index -= 1
    text: list[str] = []
    tags: dict[str, list[str]] = {}
    current = text
    for line in block:
        if match := _TAG.match(line):
            tag = match[1]
            if tag not in allowed:
                raise ValueError(f"{where}: no tag @{tag} here; it takes {sorted(allowed)}")
            if tag in tags:
                raise ValueError(f"{where}: @{tag} is said twice")
            current = tags[tag] = [match[2]]
        else:
            current.append(line)
    return Comment("\n".join(text).strip(), {tag: " ".join(part) for tag, part in tags.items()})


def plain(text: str) -> str:
    """Docstring markup as the plain backticks Markdown and TSDoc read."""
    return _ROLE.sub(r"`\1`", text).replace("``", "`")


def docstring(text: str | None) -> str:
    """A docstring without its indentation, in plain backticks."""
    return plain(inspect.cleandoc(text)) if text else ""


def wire_words(text: str) -> str:
    """The text for a reader who sees JSON, not Python: ``None`` is null there."""
    for ours, theirs in (("True", "true"), ("False", "false")):
        text = text.replace(f"`{ours}`", f"`{theirs}`")
    return re.sub(r"\bNone\b(?! of\b)", "null", text)


def paragraphs(text: str) -> list[str]:
    """The text's paragraphs, each one line; points of a list stay lines of their own."""
    out: list[str] = []
    fresh = True
    for line in text.split("\n"):
        if not line.strip():
            fresh = True
        elif fresh or _BULLET.match(line):
            out.append(line.strip())
            fresh = False
        else:
            out[-1] += " " + line.strip()
    return [re.sub(r"\s+", " ", paragraph) for paragraph in out]
