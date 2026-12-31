"""One request the engine sent to the model, as a job looks at it."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from typing import Any


def words(content: object) -> str:
    """The text of a message's content, whatever form it has."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return ""


@dataclass(frozen=True)
class Request:
    """A request: its bytes and the parts a job asks about."""

    number: int
    path: str
    headers: Mapping[str, str]
    raw: bytes

    @cached_property
    def body(self) -> dict[str, Any]:
        """The request's JSON."""
        found = json.loads(self.raw)
        if not isinstance(found, dict):
            raise ValueError("the request's body is not a JSON object")
        return found

    @property
    def model(self) -> str:
        """The model that was asked."""
        return str(self.body.get("model", ""))

    @property
    def messages(self) -> list[dict[str, Any]]:
        """The conversation as it was sent."""
        return list(self.body.get("messages") or [])

    @property
    def tools(self) -> list[str]:
        """The names of the tools the model may use."""
        return [str(t["function"]["name"]) for t in self.body.get("tools") or []]

    @property
    def system(self) -> str:
        """The system message."""
        return "\n".join(words(m.get("content")) for m in self.messages if m["role"] == "system")

    @property
    def new(self) -> str:
        """What came after the model's last reply: results, notes, the person's words."""
        found: list[str] = []
        for message in reversed(self.messages):
            if message["role"] == "assistant":
                break
            if message["role"] != "system":
                found.append(words(message.get("content")))
        return "\n".join(reversed(found))

    @property
    def text(self) -> str:
        """Every word of the conversation."""
        return "\n".join(words(m.get("content")) for m in self.messages)
