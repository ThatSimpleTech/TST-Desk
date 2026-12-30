"""Every tool call of a chat keeps an id of its own (TD-5522).

A result finds its call by id: in the conversation, in the refusals of one
reply, and in the chat window. Some model servers send the same id for every
call, or none, and then the window folds a whole turn into its first step.
The id a server sent is kept while it is new to the chat; a used or empty one
is replaced before anything reads it, so the log, the conversation and the
answer all carry the same new one. The same goes for a helper's calls: an
approval finds its call by the id as well, and a late one is not to be a yes
to the helper's next call (TD-5593).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    from .provider import ToolCall

log = logging.getLogger("tstd")


def _own_id(sent: str, used: set[str]) -> str:
    """*sent*, or a new id when that one is empty or used."""
    own = sent if sent and sent not in used else f"call_{uuid4().hex[:24]}"
    used.add(own)
    return own


def own_ids(calls: Iterable[Mapping[int, dict[str, str | int]]], used: set[str]) -> int:
    """Give each streamed call an id *used* does not hold, in place.

    *used* grows by every id kept or made. Returns how many were replaced.
    """
    replaced = 0
    for group in calls:
        for index in sorted(group):
            call = group[index]
            sent = str(call["id"])
            call["id"] = _own_id(sent, used)
            replaced += call["id"] != sent
    if replaced:
        log.debug("tool call ids replaced", extra={"extra_fields": {"count": replaced}})
    return replaced


def own_ids_of(calls: Iterable[ToolCall], used: set[str]) -> None:
    """The same for the calls of a whole reply, in one run of a helper."""
    for call in calls:
        call.id = _own_id(call.id, used)
