"""What the events of a chat's log hold together (TD-5572).

A long chat is ten thousand events in memory, most of them a few letters of an
answer. More than half of what they took was the same for all of them.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .protocol import DaemonEvent

#: The one set for all events that were given the same fields.
_given: dict[frozenset[str], set[str]] = {}
#: Ids that many events of a chat have in common.
_IDS = ("session_id", "response_id", "tool_call_id")


def share_repeated(event: DaemonEvent) -> None:
    """Let *event* hold together with the others what it only repeats.

    Pydantic notes for every object which of its fields it was given, in a set
    that takes more room than a chunk of three letters and everything else
    about it. Nothing asks a logged event for that set, so the events of one
    shape have one together. So have those of a chat, a reply and a call their
    ids.
    """
    names = frozenset(event.model_fields_set)
    object.__setattr__(event, "__pydantic_fields_set__", _given.setdefault(names, set(names)))
    values = vars(event)
    for name in _IDS:
        if type(text := values.get(name)) is str:
            values[name] = sys.intern(text)
