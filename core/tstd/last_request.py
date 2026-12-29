"""Why the provider read again, at full price, what the chat had sent before (TD-5588).

A request repeats the whole chat, and a provider that remembers the last one charges
little for the part that is the same. It matches from the start: after the first thing
that differs, everything is read anew. It also forgets after a few minutes. Which of the
two it was, only the app can tell, so it keeps in short what it sent last to each model,
and compares when the provider says how much it had remembered.

The first difference gives the reason: the model or its thinking level, the tools, the
instructions, the summary of older steps, or an older picture, result or message. When
most of what was read again stands before that difference, it is not why: then it was the
pause since the last answer, or nothing the app knows of.

Only what is lost counts: text that was sent before and was not remembered, from
:data:`WORTH_TELLING` tokens up. A provider that says nothing of its memory gets no line.
Nothing of this leaves the app but the reasons and their sums, on ``cost_update``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, NamedTuple

from .compaction_text import _SUMMARY_HEADER, FOLD_HEADER
from .protocol import ContextUsage, CostUpdate, DaemonEvent, FullRead, FullReadReason
from .provider import (
    TOOL_IMAGE_MOVED,
    ChatCompletionRequest,
    ChatMessage,
    ToolDefinition,
    content_as_text,
)

if TYPE_CHECKING:
    from .provider import Usage

#: Fewer tokens than this, sent before and read anew, are no line: the end of a request
#: always differs, and providers remember in blocks.
WORTH_TELLING = 10_000
#: What providers keep a prompt for. Of 42 recorded pauses longer than this, 42 lost it.
PAUSE_SECONDS = 300
#: A picture's share of a request, in characters of text: about 1,000 tokens.
_PICTURE = 4_000


class Part(NamedTuple):
    """One part of a request, in the order a provider reads them."""

    kind: FullReadReason
    #: Python's own hash: the text is hashed once, however often it is sent.
    mark: int
    #: In characters, to share out the tokens that the provider counted.
    size: int


@dataclass(frozen=True)
class SentRequest:
    """What one model was sent last. No *parts*: it was before the app started."""

    parts: tuple[Part, ...]
    level: int
    prompt_tokens: int
    ended: float


def _mark(value: Any) -> int:
    if isinstance(value, dict):
        return hash(tuple((key, _mark(each)) for key, each in value.items()))
    if isinstance(value, list):
        return hash(tuple(map(_mark, value)))
    return hash(value)


def _size(value: Any) -> int:
    if isinstance(value, dict):
        if value.get("type") == "image_url":
            return _PICTURE
        return sum(map(_size, value.values()))
    if isinstance(value, list):
        return sum(map(_size, value))
    return len(value) if isinstance(value, str) else 0


def _kind(message: ChatMessage, text: str) -> FullReadReason:
    if text.startswith(_SUMMARY_HEADER):
        return "summary"
    content = message.content if isinstance(message.content, list) else ()
    if TOOL_IMAGE_MOVED in text or any(part.get("type") == "image_url" for part in content):
        return "picture"
    return "result" if message.role == "tool" else "message"


def _part(kind: FullReadReason, value: list[Any]) -> Part:
    return Part(kind, _mark(value), _size(value))


def parts_of(
    messages: Sequence[ChatMessage], tools: Sequence[ToolDefinition] | None
) -> tuple[Part, ...]:
    """The tools, the instructions, the summary of older steps, then each message."""
    sent = ChatCompletionRequest(model="", messages=list(messages)).sent_messages()
    system = content_as_text(sent.pop(0).content) if sent and sent[0].role == "system" else ""
    summed = [at for mark in (FOLD_HEADER, _SUMMARY_HEADER) if (at := system.find(mark)) >= 0]
    cut = min(summed, default=len(system))
    offered = [
        [tool.function.name, tool.function.description, tool.function.parameters]
        for tool in tools or ()
        if tool.function is not None
    ]
    said = [
        _part(
            _kind(message, content_as_text(message.content)),
            [
                *(message.role, message.content, message.tool_call_id),
                *(message.reasoning_content, message.reasoning_details),
                [
                    [call.id, call.function.name, call.function.arguments]
                    for call in message.tool_calls or ()
                    if call.function is not None
                ],
            ],
        )
        for message in sent
    ]
    return (
        _part("tools", offered),
        _part("instructions", [system[:cut].rstrip()]),
        _part("summary", [system[cut:]]),
        *said,
    )


def full_read(
    before: SentRequest,
    now: SentRequest,
    remembered: int,
    waited: float,
    *,
    same_model: bool = True,
) -> tuple[FullReadReason, int] | None:
    """``(why, how many tokens)`` were read again in *now*, or None when hardly any.

    *remembered*: how much of it the provider took from its memory. *waited*: the seconds
    since the last answer ended. Without *same_model* another one answered *before*.
    """
    known = bool(before.parts)
    again = _sent_before(before.parts, now.parts) if known else 1.0
    lost = min(before.prompt_tokens, int(again * now.prompt_tokens)) - remembered
    if lost < WORTH_TELLING:
        return None
    if not same_model:
        return "model", lost
    if not known:  # nobody knows what stood in it, but a pause is reason enough
        return ("pause", lost) if waited > PAUSE_SECONDS else None
    if before.level != now.level:
        return "level", lost
    first = _first_difference(before.parts, now.parts)
    if first is not None:
        why, same = first
        if same * before.prompt_tokens - remembered < lost / 2:
            return why, lost
    return "pause" if waited > PAUSE_SECONDS else "forgotten", lost


def _sent_before(before: Sequence[Part], now: Sequence[Part]) -> float:
    """Which share of *now* was in *before*: the parts that are the same, and those that
    changed in their place, up to their old size. A new summary is new text."""
    known = {part.mark for part in before}
    # Were steps summed up, the messages stand in other places.
    in_place = len(before) - 1 if before[2] == now[2] and len(now) >= len(before) else 2
    sent = 0
    for at, part in enumerate(now):
        if part.mark in known:
            sent += part.size
        elif at < in_place:
            sent += min(part.size, before[at].size)
    return sent / (sum(part.size for part in now) or 1)


def _first_difference(
    before: Sequence[Part], now: Sequence[Part]
) -> tuple[FullReadReason, float] | None:
    """What differs first, and which share of *before* stands ahead of it. The last part of
    *before* does not count: nothing stood after it, and the list in view always differs."""
    for at, (old, new) in enumerate(zip(before[:-1], now, strict=False)):
        if old.mark == new.mark:
            continue
        if at < 3:  # the tools and the system message: nothing before them counts
            return old.kind, 0.0
        why = "picture" if "picture" in (old.kind, new.kind) else old.kind
        ahead = sum(part.size for part in before[:at])
        return why, ahead / (sum(part.size for part in before) or 1)
    return None


class FullReads:
    """A chat's last requests, by model, and what was read again so far."""

    def __init__(self) -> None:
        self._last: dict[tuple[str, str], SentRequest] = {}
        self._latest: SentRequest | None = None
        self._sums: dict[FullReadReason, FullRead] = {}

    def lines(self) -> list[FullRead]:
        """The reasons so far, the dearest first."""
        return sorted(self._sums.values(), key=lambda r: (-r.extra_cost, -r.tokens))

    def go_on_from(self, events: Iterable[DaemonEvent]) -> None:
        """Take over what the chat's log says of the time before this loop started."""
        sent: ContextUsage | None = None
        ended: float | None = None
        for event in events:
            if isinstance(event, ContextUsage):  # comes before each call
                sent, ended = event, None
            elif isinstance(event, CostUpdate):  # and this one after it
                self._sums = {line.reason: line for line in event.full_reads}
                ended = ended or event.ts
        if sent is not None and sent.model and ended is not None:
            self._latest = SentRequest((), 0, sent.used_tokens, ended)
            self._last["", sent.model] = self._latest

    def answering(self, server: str, model: str, now: float) -> None:
        """The model began to answer, and then nobody said what the call took: what it was
        sent stays unknown, but it was no pause."""
        for key in ((server, model), ("", model)):
            if key in self._last:
                self._last[key] = replace(self._last[key], ended=now)

    def note(
        self,
        server: str,
        model: str,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolDefinition] | None,
        level: dict[str, Any] | None,
        usage: Usage,
        *,
        asked: float,
        ended: float,
        price: float,
    ) -> None:
        """Take in a call that was answered. *price*: what a token costs more when it is
        read than when it is remembered."""
        now = SentRequest(parts_of(messages, tools), _mark(level or {}), usage.prompt_tokens, ended)
        own = self._last.get((server, model)) or self._last.pop(("", model), None)
        before, remembered = own or self._latest, usage.cached_prompt_tokens
        found = None
        if before is not None and remembered is not None:
            waited = asked - before.ended
            found = full_read(before, now, remembered, waited, same_model=own is not None)
        self._last[server, model] = self._latest = now
        if found is not None:
            self._add(*found, price)

    def _add(self, why: FullReadReason, tokens: int, price: float) -> None:
        had = self._sums.get(why)
        self._sums[why] = FullRead(
            reason=why,
            times=1 + (had.times if had else 0),
            tokens=tokens + (had.tokens if had else 0),
            extra_cost=round(max(0.0, price) * tokens + (had.extra_cost if had else 0.0), 6),
        )
