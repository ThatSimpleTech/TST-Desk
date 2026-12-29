"""Model-written compaction summaries (TD-5128).

The extractive summary keeps 200 characters of each folded message, which
on a 32k-65k window loses the goal, the decisions and the files within a
couple of compactions. With ``compaction.summary: model`` the worker tier
writes a structured summary instead (goal, decisions, files touched, open
items), from ``compaction.summary_prompt`` or the built-in prompt. A worker
that fails, runs past ``summary_timeout_seconds``, is cut off at its token
cap, or answers without the built-in prompt's four headings leaves the
extractive summary in its place: compaction never fails with the worker, and
waits no longer than that once the worker's server takes the request. The
last good summary stays whole in it, and the compaction says why
(``CompactionStats.fallback``, TD-5519).

So that the turn that crosses the budget need not wait, the summary can be
written ahead (``background_percent``): once a request passes that share of
the compaction budget, the turns the *next* turn's compaction would fold
(everything before the last user turn) are summarized in the background,
while the turn runs. A compaction that folds exactly those turns takes the
summary ready-made; one that folds other turns writes its own. Tool results
are left out of the match, because clearing stale results (TD-5115) changes
them after the summary was written and the summary is no worse for having
seen them whole.

When the model that answers is also the worker, on one server of the person's
own, a summary beside the answer would slow it down (TD-5512). It is then
written once the turn is over, while the chat is idle, and gives way to the
next turn's answer. A compaction that needs it sooner writes it at once. A
hosted service answers side by side, so there it is written during the turn.
Summaries are written one at a time whoever answers.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, replace
from typing import NamedTuple
from urllib.parse import urlsplit

from .abortable import Abortable, TurnAborted, call_until_abort
from .compaction import (
    KEEP_USER_TURNS,
    LONG_TURN_STEPS,
    MAX_GUIDANCE_CHARS,
    CompactionStats,
    auto_span,
    budget_threshold,
    compact_on_request,
    estimate_tokens,
    find_compaction_point,
    manual_span,
    maybe_compact,
)
from .compaction_files import FileAccess, read_recent_files, recent_files
from .compaction_text import is_summary, summary_core, user_words
from .compaction_words import level
from .config import CompactionConfig, TierConfig
from .context.tokens import TokenCounter
from .effort import with_effort
from .endpoint_gate import endpoint_key
from .logging import get_logger
from .net import is_private_or_loopback_url
from .provider import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    MessageContent,
    ProviderError,
    ToolDefinition,
    content_as_text,
)

log = get_logger("tstd.compaction_model")

SUMMARY_HEADINGS = ("## Goal", "## Decisions", "## Files touched", "## Open items")

DEFAULT_SUMMARY_PROMPT = """\
You write the summary that replaces the earlier part of a coding agent's
conversation when its context window fills. The agent keeps working from
your summary and the turns after it, so keep what it needs to carry on and
drop the chatter. Answer in Markdown with exactly these four headings, in
this order, and nothing before the first:
## Goal
## Decisions
## Files touched
## Open items
Goal: what the user wants overall, in their words where it matters.
Decisions: what was chosen and why, and approaches ruled out.
Files touched: each file read, created or changed, by path, with one line
on what happened to it.
Open items: what is unfinished, failing, or promised next.
Write "none" under a heading with nothing to say. Do not call tools."""

# Per message, what the worker sees of a folded turn.
_CHARS_PER_TEXT = 4_000
_CHARS_PER_TOOL_RESULT = 1_500
_CHARS_PER_TOOL_ARGS = 300
# Conservative characters per token when sizing the transcript for the
# worker's window: code and paths run below the usual four.
_CHARS_PER_TOKEN = 3
# Room left in the worker's window for the prompt and message overhead.
_PROMPT_RESERVE_TOKENS = 1_000
# After this a stopped summary that still runs is cancelled once more.
_STOP_AGAIN_SECONDS = 0.05
# What prompt_images and image_fit put in a message for an image.
_IMAGE_NOTE = re.compile(r"\[Image (?:not shown: |shrunk from ).*\]")
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)

# What a summary carries as still current. A function where finding it out takes work:
# most requests fold nothing.
Carry = str | Callable[[], str]

Complete = Callable[[ChatCompletionRequest], Awaitable[ChatCompletionResponse | ProviderError]]


# How a transcript that is too long gives way (TD-5597): the user's words that the new summary
# has anyway, then what tools printed, what the agent said, and last what the user wrote.
_AGAIN, _TOOL, _SAID, _USER, _SUMMARY = range(5)
# Shortened to so much before a message is left out.
_LEAST_CHARS = 200


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


@dataclass
class _Line:
    """What the worker sees of one message, or of one call in it."""

    text: str
    kind: int
    message: int


def _lines(message: ChatMessage, at: int) -> list[_Line]:
    text = content_as_text(message.content)
    if is_summary(message):
        summary = f"Summary of still earlier turns:\n{summary_core(text)}"
        return [
            _Line(summary, _SUMMARY, at),
            _Line(user_words(text).text().strip(), _AGAIN, at),
        ]
    if message.role == "user":
        who, kind = ("Done-check", _SAID) if message.check else ("User", _USER)
        return [_Line(f"{who}: {_cut(text, _CHARS_PER_TEXT)}", kind, at)]
    if message.role == "tool":
        return [_Line(f"Tool result: {_cut(text, _CHARS_PER_TOOL_RESULT)}", _TOOL, at)]
    if message.role == "assistant":
        lines = [_Line(f"Assistant: {_cut(text, _CHARS_PER_TEXT)}", _SAID, at)]
        lines = lines if text.strip() else []
        for call in message.tool_calls or ():
            if call.function is not None:
                args = _cut(call.function.arguments or "", _CHARS_PER_TOOL_ARGS)
                lines.append(_Line(f"Assistant called {call.function.name}({args})", _TOOL, at))
        return lines
    return [_Line(_cut(text, _CHARS_PER_TEXT), _SAID, at)]


def _over(lines: Sequence[_Line], max_chars: int) -> int:
    """By how many characters *lines* are too long."""
    return sum(len(line.text) + 1 for line in lines) - max_chars


def _shorten_kind(lines: Sequence[_Line], kind: int, max_chars: int) -> None:
    """Cut the longest lines of *kind* until all *lines* fit, or each has little left."""
    lengths = [len(line.text) for line in lines if line.kind == kind]
    room = sum(lengths) - max(_over(lines, max_chars), 0)
    most = max(level(lengths, room) - 1, _LEAST_CHARS)
    for line in lines:
        if line.kind == kind:
            line.text = _cut(line.text, most)


def transcript(dropped: Sequence[ChatMessage], max_chars: int) -> str:
    """The folded turns as the worker reads them, within *max_chars*.

    A prior summary is kept whole. When the rest is over, the longest results and calls of
    tools are shortened first, then what the agent said; then the oldest of both are left
    out, so what it did last survives. The user's messages go last, in the same way (TD-5597).
    """
    lines = [line for at, m in enumerate(dropped) for line in _lines(m, at) if line.text]
    left_out: set[int] = set()
    if _over(lines, max_chars) > 0:
        lines = [line for line in lines if line.kind != _AGAIN]
    for kinds in ((_TOOL, _SAID), (_USER,)):
        for kind in kinds:
            if _over(lines, max_chars) > 0:
                _shorten_kind(lines, kind, max_chars)
        while _over(lines, max_chars) > 0:
            oldest = next((line.message for line in lines if line.kind in kinds), None)
            if oldest is None:
                break
            lines = [line for line in lines if line.message != oldest]
            left_out.add(oldest)
    text = "\n".join(line.text for line in lines)
    if left_out:
        text = f"[{len(left_out)} earlier messages left out to fit]\n{text}"
    return text[:max_chars]


def _spoken(content: MessageContent | None) -> str:
    """A message's text without the notes that stand for images.

    An image can be left out or shrunk to fit a request after the summary
    was written, which changes nothing the summary says.
    """
    lines = content_as_text(content).split("\n")
    return "\n".join(line for line in lines if not _IMAGE_NOTE.fullmatch(line))


def _fingerprint(dropped: Sequence[ChatMessage], guidance: str) -> str:
    """Which turns a summary stands for, tool result text and image notes aside."""
    digest = hashlib.sha256(guidance.encode("utf-8"))
    for message in dropped:
        calls = [
            (c.id, c.function.name, c.function.arguments)
            for c in message.tool_calls or ()
            if c.function is not None
        ]
        text = "" if message.role == "tool" else _spoken(message.content)
        row = [message.role, message.tool_call_id or "", text, calls]
        digest.update(json.dumps(row, sort_keys=True).encode("utf-8"))
    return digest.hexdigest()


_HEADING_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(
        rf"(?im)^[ \t]*(?:#{{1,6}}[ \t]+|\*\*)"
        rf"{re.escape(h.removeprefix('## '))}"
        rf"(?::?\*\*|\*\*:?|:)?[ \t]*$"
    )
    for h in SUMMARY_HEADINGS
)


def usable_summary(text: str, *, custom_prompt: bool) -> str | None:
    """The worker's answer as a summary body, or None if it is not one.

    Thinking a model left inline is dropped. The built-in prompt's answer
    must carry its four headings, in order (tolerating minor markdown
    heading level, bold, case, or trailing colon variations); a custom
    prompt's must only be non-empty, since the user chose its shape.
    """
    body = _THINK.sub("", text).strip()
    if not body:
        return None
    if custom_prompt:
        return body
    at = 0
    first_start: int | None = None
    for pattern in _HEADING_PATTERNS:
        found = pattern.search(body, at)
        if found is None:
            return None
        if first_start is None:
            first_start = found.start()
        at = found.end()
    assert first_start is not None
    return body[first_start:]


class _Fit(NamedTuple):
    """What a request is measured by: the tier's budget, its counter, the tools sent.

    ``held_back`` is whether its summaries wait for the end of the turn.
    """

    tier: TierConfig
    counter: TokenCounter
    tools: Sequence[ToolDefinition] | None
    held_back: bool


def _hosted(url: str) -> bool:
    """Whether *url* is a hosted service: ``https`` at a name of the internet's."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme != "https" or is_private_or_loopback_url(url):
        return False
    host = (parts.hostname or "").rstrip(".")
    if "." not in host or host.endswith((".internal", ".home.arpa")):
        return False
    return not host.rpartition(".")[2].isdigit()  # an address is not a name


def _slows(a: TierConfig, b: TierConfig) -> bool:
    """Whether a call to one tier slows a call to the other down (TD-5512).

    That is the same model on the same server, when the server is the
    person's own. A hosted service answers calls side by side.
    """
    if a.slug != b.slug or _hosted(a.base_url):
        return False
    if a.base_url == b.base_url:
        return True
    server = endpoint_key(a.base_url)
    return server is not None and server == endpoint_key(b.base_url)


@dataclass
class _Ahead:
    key: str
    task: asyncio.Task[str | None]
    # Why it failed, once it has (TD-5519).
    why: str = ""

    @property
    def failed(self) -> bool:
        """Written, with nothing to show for it. One that was stopped did not fail."""
        task = self.task
        if not task.done() or task.cancelled():
            return False
        return task.exception() is not None or task.result() is None

    def stop(self) -> None:
        """Cancel the writing, and make sure of it (TD-5512).

        A cancel that lands as the connection opens is lost: anyio's
        ``connect_tcp`` ends its own scope with one and takes this one along.
        """
        self.task.cancel()
        self.task.get_loop().call_later(_STOP_AGAIN_SECONDS, self._stop_again)

    def _stop_again(self) -> None:
        if not self.task.done():
            self.task.cancel()


class CompactionSummarizer:
    """Writes compaction summaries on the worker tier, and ahead of need.

    One per agent loop. *complete* is the worker call (cost is recorded by
    the caller); *access* is what the files read again may touch.
    """

    def __init__(
        self,
        settings: CompactionConfig,
        worker: TierConfig,
        complete: Complete,
        access: Callable[[], FileAccess],
        called_at: Callable[[TierConfig], TierConfig] = lambda tier: tier,
    ) -> None:
        self.settings = settings
        self.worker = worker
        self._complete = complete
        self._access = access
        self._called_at = called_at
        # The span a fold in the middle of this turn takes and the one the
        # next turn's fold takes. A finished one stays until the next request
        # near the budget, or the next fold.
        self._ahead: dict[str, _Ahead] = {}
        # They are written one at a time (TD-5512).
        self._writing = asyncio.Lock()
        # The one a compaction is waiting for.
        self._awaited: _Ahead | None = None
        # What the last request was fitted to: turn_over measures with it.
        self._fit: _Fit | None = None
        # The last compaction waited for a summary that failed. Until the
        # worker writes one again, each summary is asked for once.
        self._gave_up = False
        # A turn has ended since the last prefetch.
        self._new_turn = False
        # Why the last :meth:`summarize` has no summary (TD-5519). None when
        # it has one, or when none was asked for.
        self.failure: str | None = None

    @property
    def enabled(self) -> bool:
        return self.settings.summary == "model" and bool(self.worker.slug)

    def rebind(self, settings: CompactionConfig, worker: TierConfig) -> None:
        """Follow a preset switch: later summaries use its worker and settings.

        A summary being written ahead by the old worker is dropped, so a
        fold never uses one written to the old preset's settings. One that
        a compaction is waiting for stays: ``/compact`` on an idle chat
        does not hold the switch up, and began under the old preset.
        """
        if settings == self.settings and worker == self.worker:
            return
        awaited = self._awaited
        if awaited is not None:
            self._forget(awaited)
        self.close()
        if awaited is not None:
            self._ahead[awaited.key] = awaited
        self.settings = settings
        self.worker = worker
        self._gave_up = False

    def close(self) -> None:
        """Stop a summary being written ahead; the loop has ended."""
        self._fit = None
        self._keep(())

    def _keep(self, keys: Collection[str]) -> None:
        """Drop every summary but those of *keys*, and stop its writing."""
        for key in [k for k in self._ahead if k not in keys]:
            self._ahead.pop(key).stop()

    def _start(self, key: str, dropped: Sequence[ChatMessage], guidance: str = "") -> _Ahead:
        """Write the summary of *dropped*, after any other being written."""

        async def write() -> str | None:
            # A step later: a caller that sends its own request without
            # waiting for anything goes first. The loop logs an event
            # before it sends, so there the summary can still get ahead.
            await asyncio.sleep(0)
            async with self._writing:
                body, ahead.why = await self._write(dropped, guidance)
            if body is not None:
                self._gave_up = False
            return body

        ahead = self._ahead[key] = _Ahead(key, asyncio.create_task(write()))
        return ahead

    def _retry(self, ahead: _Ahead) -> bool:
        """Whether *ahead* failed and is worth asking for again."""
        return ahead.failed and not self._gave_up

    def _forget(self, ahead: _Ahead) -> None:
        if self._ahead.get(ahead.key) is ahead:
            del self._ahead[ahead.key]

    def turn_over(self, conversation: Sequence[ChatMessage], *, more_waiting: bool = False) -> None:
        """The turn has ended and the chat is idle (TD-5512).

        One still being written that the next turn cannot fold is stopped:
        it would hold up the one that it can. Where summaries are held back
        while a turn runs, they are written now, one that failed included;
        elsewhere the next turn asks for them. Nothing happens when
        *more_waiting*, a message that starts the next turn right away, or
        while a ``/compact`` waits for its summary: that is about to change
        what the next turn folds.
        """
        self._new_turn = True
        fit = self._fit
        if more_waiting or fit is None or self._awaited is not None:
            return
        messages = list(conversation)
        folds = self._next_folds(messages, fit)
        wanted = {_fingerprint(dropped, ""): dropped for dropped in folds}
        ready = [k for k, a in self._ahead.items() if a.task.done() and not a.failed]
        self._keep([*wanted, *ready])
        if not fit.held_back or not self._near(messages, fit):
            return
        for key, dropped in wanted.items():
            ahead = self._ahead.get(key)
            if ahead is None or self._retry(ahead):
                self._start(key, dropped)

    def _near(self, messages: list[ChatMessage], fit: _Fit) -> bool:
        """Whether *messages* are over ``background_percent`` of the budget."""
        used = estimate_tokens(messages, fit.counter, fit.tools)[0]
        return used * 100 >= budget_threshold(fit.tier) * self.settings.background_percent

    def _next_folds(self, conversation: list[ChatMessage], fit: _Fit) -> list[list[ChatMessage]]:
        """What the next turn's compaction may fold of a finished *conversation*.

        The turns before the last one. A last turn that was a long task is
        folded with them once it is over the budget by itself (TD-5178):
        when it already is, only that, and when the next question may take
        it there, that comes second.
        """
        last = max(find_compaction_point(conversation, keep_user_turns=1), 1)
        spans = [conversation[1:last]]
        kept = [conversation[0], *conversation[last:]]
        steps = sum(1 for m in kept if m.role == "assistant")
        if steps > LONG_TURN_STEPS and self._near(kept, fit):
            # Measured behind a next question, as the next turn will: that
            # leaves out the thinking a running turn sends back.
            behind = [*kept, ChatMessage(role="user", content="")]
            if estimate_tokens(behind, fit.counter, fit.tools)[0] > budget_threshold(fit.tier):
                spans.clear()
            spans.append(conversation[1:])
        return [span for span in spans if span]

    async def _write(self, dropped: Sequence[ChatMessage], guidance: str) -> tuple[str | None, str]:
        """The worker's summary of *dropped*, or None and why there is none."""
        settings = self.settings
        room = self.worker.context_window - settings.summary_max_tokens - _PROMPT_RESERVE_TOKENS
        payload = transcript(dropped, max(2_000, room * _CHARS_PER_TOKEN))
        if guidance:
            payload = f"The user asked you to keep this in view: {guidance}\n\n{payload}"
        prompt = settings.summary_prompt.strip()
        # TD-5513: at its usual level a model can think until
        # summary_max_tokens is gone and leave no summary.
        worker = self.worker
        extra_body = worker.extra_body
        if "reasoning_effort" not in (extra_body or {}):
            extra_body = with_effort(extra_body, "low", tier_supports=worker.reasoning_effort)
        request = ChatCompletionRequest(
            model=worker.require_slug(),
            messages=[
                ChatMessage(role="system", content=prompt or DEFAULT_SUMMARY_PROMPT),
                ChatMessage(role="user", content=f"Conversation to summarize:\n{payload}"),
            ],
            tools=None,
            max_tokens=settings.summary_max_tokens,
            temperature=0.0,
            extra_body=extra_body,
            retry_on_timeout=False,
        )
        try:
            async with asyncio.timeout(settings.summary_timeout_seconds) as limit:
                request = replace(request, on_line=_pauses(limit))
                response = await self._complete(request)
                refused = isinstance(response, ProviderError) and response.code == "bad_request"
                # Some models refuse an effort beside temperature 0. Not after a
                # preset switch: the request would go to the new worker.
                if refused and extra_body != worker.extra_body and self.worker is worker:
                    response = await self._complete(replace(request, extra_body=worker.extra_body))
        except TimeoutError:
            return _fallback(f"no summary after {settings.summary_timeout_seconds:g} seconds")
        except Exception as e:
            # The worker's client can fail before it sends (a keychain
            # error, say); the summary falls back rather than the turn.
            return _fallback(f"{type(e).__name__}: {e}")
        if isinstance(response, ProviderError):
            return _fallback(response.message)
        if response.finish_reason == "length":
            return _fallback("the answer was cut off at summary_max_tokens")
        body = usable_summary(content_as_text(response.message.content), custom_prompt=bool(prompt))
        return (body, "") if body is not None else _fallback("the answer was not a summary")

    async def summarize(
        self,
        dropped: Sequence[ChatMessage],
        guidance: str = "",
        *,
        abort: Abortable | None = None,
    ) -> str | None:
        """The worker's summary of *dropped*, or None for the extractive one.

        A summary written ahead of exactly these turns is used as it is,
        or waited for if it is still being written. One that had already
        failed is written again (TD-5512), unless the last compaction waited
        for one that failed too: a worker that cannot do it would cost that
        wait at every compaction.

        With *abort* (the turn's session), Stop ends the wait (ERR2A-05):
        ``TurnAborted`` is raised and nothing is folded. The summary itself
        is not cancelled here: a later fold of the same span can still use
        it, and any other fold cancels it as before.

        :attr:`failure` says why there is none (TD-5519).
        """
        self.failure = None
        if not self.enabled or not dropped:
            return None
        key = _fingerprint(dropped, guidance)
        ahead = self._ahead.pop(key, None)
        # This fold changes the conversation, so a summary written ahead of
        # any other span will never match: stop paying for it. First, so
        # that this one is not behind it in line (TD-5512).
        self._keep(())
        if ahead is None or self._retry(ahead):
            ahead = self._start(key, dropped, guidance)
        worker = self.worker
        self._ahead[key] = self._awaited = ahead
        try:
            if abort is not None:
                # Shielded: Stop leaves the summary running and cached.
                await call_until_abort(asyncio.shield(ahead.task), abort)
            body = await asyncio.shield(ahead.task)
        except asyncio.CancelledError:
            # The summary was cancelled (close() as the loop ended), not
            # this call: fall back to the extractive one rather than end
            # compact_now (TD-5161).
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                if abort is None:
                    ahead.stop()  # nobody else waits for a ``/compact``'s
                if abort is None or ahead.task.cancelled():
                    self._forget(ahead)
                raise
            body = None
            ahead.why = "it was stopped"
        finally:
            if self._awaited is ahead:
                self._awaited = None
        if worker is self.worker:  # no preset switch meanwhile
            self._gave_up = ahead.failed
        self._forget(ahead)
        if body is None:
            self.failure = ahead.why
        return body

    def prefetch(
        self,
        messages: list[ChatMessage],
        tier: TierConfig,
        counter: TokenCounter,
        tools: Sequence[ToolDefinition] | None,
        *,
        stopping: bool = False,
    ) -> bool:
        """Start writing the next compaction's summaries if it is near.

        Near means the prompt is over ``background_percent`` of the
        compaction budget. Two spans can be next: the turns before the
        last two user turns, which a fold in the middle of this turn takes
        (agentic turns grow with tool results, so this is the usual
        crossing), and those before the last user turn, which the next
        turn's fold, or ``/compact``, takes. The first is usually the
        second of the request before, so it is already being written.
        A summary for any other span is stopped. Returns True when a
        summary was started.

        *tier* is the one about to answer. When it is the worker's own
        model on one server of the person's own (TD-5512), nothing is
        started here and whatever is still being written stops:
        :meth:`turn_over` writes what the next turn needs. One that failed
        is tried again once the turn it failed in is over, not at every step
        of it. A turn that is *stopping* sends no request for a summary to
        be in the way of.
        """
        in_the_way = _slows(tier, self._called_at(self.worker))
        self._fit = None
        for key, ahead in list(self._ahead.items()):
            if in_the_way and not stopping and not ahead.task.done():
                self._ahead.pop(key).stop()
            elif self._new_turn and self._retry(ahead):
                del self._ahead[key]
        self._new_turn = False
        if not self.enabled or self.settings.background_percent <= 0:
            return False
        fit = self._fit = _Fit(tier, counter, tools, in_the_way)
        if not self._near(messages, fit):
            return False
        wanted: dict[str, list[ChatMessage]] = {}
        for keep in (KEEP_USER_TURNS, 1):
            cut = find_compaction_point(messages, keep_user_turns=keep)
            if cut > 1:
                dropped = list(messages[1:cut])
                wanted[_fingerprint(dropped, "")] = dropped
        self._keep(wanted)
        if in_the_way:
            return False
        started = False
        for key, dropped in wanted.items():
            if key not in self._ahead:
                self._start(key, dropped)
                started = True
        return started

    async def files(
        self,
        dropped: Sequence[ChatMessage],
        kept: Sequence[ChatMessage],
        counter: TokenCounter,
        room: int,
    ) -> str:
        """The files read again under the summary, within *room* tokens."""
        settings = self.settings
        budget = min(settings.reinject_tokens, room)
        if settings.reinject_files <= 0 or budget <= 0:
            return ""
        paths = recent_files(dropped, kept)
        if not paths:
            return ""
        return await read_recent_files(
            paths,
            self._access(),
            counter,
            max_files=settings.reinject_files,
            max_tokens=budget,
        )


def _pauses(limit: asyncio.Timeout) -> Callable[[bool], None]:
    """Stop *limit* while the request waits in line for its server (TD-5512)."""
    now = asyncio.get_running_loop().time
    left = 0.0

    def on_line(waiting: bool) -> None:
        nonlocal left
        if waiting:
            due = limit.when()
            left = 0.0 if due is None else due - now()
            limit.reschedule(None)
        else:
            limit.reschedule(now() + left)

    return on_line


def _fallback(reason: str) -> tuple[None, str]:
    log.warning(
        "compaction summary fell back to extractive",
        extra={"extra_fields": {"reason": reason}},
    )
    return None, reason


def _room_for_files(tier: TierConfig | None, without: CompactionStats) -> int:
    """Tokens the files may take: half the headroom left under the budget.

    Half, so the files never bring the next request back to the budget
    the compaction just got it under.
    """
    if tier is None:
        return 0
    return max(0, budget_threshold(tier) - without.tokens_after) // 2


async def _carry_text(carry: Carry) -> str:
    return carry if isinstance(carry, str) else await asyncio.to_thread(carry)


async def compact_auto(
    messages: list[ChatMessage],
    tier: TierConfig,
    counter: TokenCounter,
    tools: Sequence[ToolDefinition] | None,
    *,
    carry: Carry,
    summarizer: CompactionSummarizer | None,
    abort: Abortable | None = None,
) -> tuple[list[ChatMessage], CompactionStats | None]:
    """:func:`maybe_compact`, with the worker's summary and the files.

    Stop during the summary (with *abort*) folds nothing: the next turn
    folds with the worker's summary instead of a weaker one now.
    """
    span = auto_span(messages, tier, counter, tools)
    if span is None:
        return messages, None
    if summarizer is None:
        carry = await _carry_text(carry)
        return maybe_compact(messages, tier, counter, tools, carry=carry)
    start, end = span
    try:
        body = await summarizer.summarize(messages[start:end], abort=abort)
    except TurnAborted:
        return messages, None
    carry = await _carry_text(carry)
    failed = summarizer.failure if body is None else None
    folded, stats = maybe_compact(messages, tier, counter, tools, carry=carry, body=body)
    if stats is None:
        return folded, None
    files = await summarizer.files(
        messages[start:end], messages[end:], counter, _room_for_files(tier, stats)
    )
    if files:
        folded, stats = maybe_compact(
            messages, tier, counter, tools, carry=carry, body=body, files=files
        )
    return folded, stats and replace(stats, fallback=failed)


async def compact_manual(
    messages: list[ChatMessage],
    tier: TierConfig | None,
    counter: TokenCounter,
    tools: Sequence[ToolDefinition] | None,
    *,
    guidance: str,
    from_position: int | None,
    carry: Carry,
    summarizer: CompactionSummarizer | None,
) -> tuple[list[ChatMessage], CompactionStats] | None:
    """:func:`compact_on_request`, with the worker's summary and the files."""
    span = manual_span(messages, from_position)
    if span is None:
        return None
    window = tier.context_window if tier is not None else None
    if summarizer is None:
        carry = await _carry_text(carry)
        return compact_on_request(
            messages,
            counter,
            tools,
            guidance=guidance,
            from_position=from_position,
            carry=carry,
            window=window,
        )
    start, end = span
    guidance = guidance.strip()[:MAX_GUIDANCE_CHARS]
    dropped, kept = messages[start:end], messages[end:]
    body = await summarizer.summarize(dropped, guidance)
    failed = summarizer.failure if body is None else None
    kept_text = await _carry_text(carry)

    def run(files: str = "") -> tuple[list[ChatMessage], CompactionStats] | None:
        return compact_on_request(
            messages,
            counter,
            tools,
            guidance=guidance,
            from_position=from_position,
            carry=kept_text,
            body=body,
            files=files,
            window=window,
        )

    plain = run()
    if plain is None:
        return None
    # A /compact the user asked for must not leave the prompt larger than
    # it was: the files may take no more than the fold saved.
    stats = plain[1]
    room = min(_room_for_files(tier, stats), max(0, stats.tokens_before - stats.tokens_after))
    files = await summarizer.files(dropped, kept, counter, room)
    folded, stats = (run(files) if files else None) or plain
    return folded, replace(stats, fallback=failed)
