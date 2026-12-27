"""Every tool call of a chat keeps an id of its own (TD-5522).

A result finds its call by id: in the conversation, in the refusals of one
reply, and in the chat window. Some model servers send the same id for every
call, or none, and then the window folds a whole turn into its first step.
The id a server sent is kept while it is new to the chat; a used or empty one
is replaced before anything reads it, so the log, the conversation and the
answer all carry the same new one.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from uuid import uuid4

log = logging.getLogger("tstd")


def own_ids(calls: Iterable[Mapping[int, dict[str, str | int]]], used: set[str]) -> int:
    """Give each streamed call an id *used* does not hold, in place.

    *used* grows by every id kept or made. Returns how many were replaced.
    """
    replaced = 0
    for group in calls:
        for index in sorted(group):
            call = group[index]
            sent = str(call["id"])
            if not sent or sent in used:
                sent = f"call_{uuid4().hex[:24]}"
                call["id"] = sent
                replaced += 1
            used.add(sent)
    if replaced:
        log.debug("tool call ids replaced", extra={"extra_fields": {"count": replaced}})
    return replaced
