"""A replay that came many events to a message, one by one again.

An engine may answer ``attach`` with ``replay_events``, to a window that says it reads them: many
of the chat's events in one message, and pieces of one text that follow each other as one event
with the last piece's number.
"""

from __future__ import annotations

from typing import Any


def opened(message: Any) -> list[tuple[int | None, Any]]:
    """The events in the message, each with the first number it stands for.

    Any other message is there alone, and stands for its own number.
    """
    if not isinstance(message, dict) or message.get("type") != "replay_events":
        return [(None, message)]
    found: list[tuple[int | None, Any]] = []
    first = int(message["first_seq"])
    for event in message["events"]:
        found.append((first, event))
        first = int(event["seq"]) + 1
    return found
