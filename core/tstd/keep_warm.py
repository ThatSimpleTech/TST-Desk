"""Keep the provider's memory of a chat awake while its turn waits (TD-5596).

A provider that remembers the last request charges little for what the next one repeats,
but it forgets after some five minutes. A build, an approval or a question to the person
often takes longer, and then the whole chat is read again at the full price. A small call
before that, the last request again with room for one word of answer, keeps the memory:
measured, it costs a 29th of reading the chat anew. The answer is thrown away.

Only for the models under ``keep_prompt_warm`` in ``config.yaml``, those with which it was
measured, and only when a remembered token has a price of its own, below a new one's.

A pause's calls end when the next one would bring them to what reading the chat once costs
more. A call that found the chat forgotten, was answered with more than a word or was
refused shows that it does not work there: that server and model get no more of them until
TST Desk starts again.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from .abortable import over
from .config import resolve_base_url
from .logging import get_logger
from .prompt_caching import first_fitting
from .provider import SERVER_BUSY, ProviderError

if TYPE_CHECKING:
    from .config import KeepPromptWarmRule, ModelConfig, TierConfig
    from .cost import CostTracker
    from .loop import ProviderLike
    from .provider import ChatCompletionRequest, Usage
    from .router import TierName
    from .session import Session

log = get_logger("tstd.keep_warm")

#: Who made the call, in the audit log.
SOURCE = "keep"
#: More tokens than this are no short answer: the model did not take the limit of one.
#: A model that thinks may write a few before it stops (four, measured).
SHORT_ANSWER = 50
#: Less than this share remembered is a chat that was forgotten: what other chats share
#: with it, the tools and the instructions, may still be known (2 %, in recorded ones).
KNOWN = 0.5
#: How late a call may still go out, as a share of the rule's seconds: 240 become the 300
#: that providers remember. Later, the computer slept or the server's slots were taken.
LATE = 1.25
#: How often a server whose slots are all taken is looked at again, in seconds.
BUSY = 5.0

#: Servers and models that it did not work with since TST Desk started.
_OFF: set[tuple[str, str]] = set()

# By name, so that a test can put its own clock here.
_now = time.time
_sleep = asyncio.sleep


def keep_rule(config: ModelConfig, tier: TierConfig) -> KeepPromptWarmRule | None:
    """The ``keep_prompt_warm`` rule for *tier*'s model. None too when its entry has
    ``prompt_cache: false``: who wants nothing remembered pays for no memory."""
    if not tier.prompt_cache:
        return None
    server = resolve_base_url(config, tier)
    return first_fitting(config.keep_prompt_warm, server, tier.slug or "")


@dataclass(frozen=True)
class _Answered:
    """The last request of the chat, and what keeping it is worth."""

    provider: ProviderLike
    request: ChatCompletionRequest
    server: str
    tier: TierName
    cfg: TierConfig
    seconds: float
    #: The call took so long that the memory may have ended before its answer did.
    slow: bool
    #: When the answer ended. From then on providers count, not from the question: of
    #: recorded requests over 300 seconds after the one before, but sooner after its
    #: answer, those within 295 seconds were remembered.
    ended: float
    #: What it costs more, in dollars, to read this request anew than from memory.
    worth: float
    #: What a small call will cost, before the first one says it.
    small: float


class KeepWarm:
    """One chat's (or helper's) last request, and the small calls while its turn waits."""

    def __init__(
        self,
        session: Session,
        tracker: CostTracker,
        config: ModelConfig,
        *,
        worker_id: str | None = None,
        parent_call_id: str | None = None,
        stop_reason: Callable[[float], str] | None = None,
        on_cost: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._session = session
        self._tracker = tracker
        self._config = config
        self._worker_id = worker_id
        self._parent_call_id = parent_call_id
        self._stop_reason = stop_reason
        self._on_cost = on_cost
        self._last: _Answered | None = None
        self.spent = 0.0

    def answered(
        self,
        provider: ProviderLike,
        request: ChatCompletionRequest,
        usage: Usage | None,
        tier: TierName,
        cfg: TierConfig,
        *,
        took: float,
    ) -> None:
        """Take note of the chat's own last call. *took*: its seconds, answer and all.
        Without *usage* nobody knows what it was, and there is nothing to keep."""
        self._last = None
        # The chat's own settings: they change with a switch to another model (TD-1721).
        rule = keep_rule(self._session.config or self._config, cfg)
        if rule is None or usage is None or (cfg.base_url, request.model) in _OFF:
            return
        price = self._tracker.prices_now(tier, cfg)
        read, kept = price.input_price, price.cache_read_price
        if not 0 < kept < read:
            return
        self._last = _Answered(
            provider,
            replace(request, stream=False, max_tokens=1, one_try=True, aside=True),
            cfg.base_url,
            tier,
            cfg,
            rule.seconds,
            slow=took > LATE * rule.seconds,
            ended=_now(),
            worth=usage.prompt_tokens * (read - kept) / 1_000_000,
            small=usage.prompt_tokens * kept / 1_000_000,
        )

    @contextlib.asynccontextmanager
    async def while_waiting(self) -> AsyncIterator[None]:
        """Make the small calls while the body runs. One that is still under way when it
        ends is given up: the turn's next request goes out at once."""
        last = self._last
        if last is None:
            yield
            return
        calls = asyncio.create_task(self._keep(last))
        try:
            yield
        finally:
            calls.cancel()
            await over(calls)

    async def _keep(self, last: _Answered) -> None:
        count, spent, why = 0, 0.0, ""
        used, small, late = last.ended, last.small, last.slow
        due = used + last.seconds
        try:
            while not why:
                await _sleep(max(0.0, due - _now()))
                why = self._not_now(last, used, spent + small, next_cost=small)
                if why:
                    break
                answer = await last.provider.chat_completion(last.request)
                if isinstance(answer, ProviderError) and answer.code == SERVER_BUSY:
                    due, late = _now() + BUSY, True
                    continue
                if isinstance(answer, ProviderError):
                    why = f"the call failed: {answer.code}"
                    if 400 <= answer.status_code < 500 and not answer.retryable:
                        self._give_up(last, why)
                    break
                used, count = _now(), count + 1
                due = used + last.seconds
                if answer.usage is None:
                    why = "the server does not say what it remembered"
                    self._give_up(last, why)
                    break
                small = await self._paid(last, answer.usage, used)
                spent += small
                if answer.usage.completion_tokens > SHORT_ANSWER:
                    why = "the model wrote more than a word"
                    self._give_up(last, why)
                elif not _known(answer.usage):
                    why = "the chat was not remembered"
                    if not late:  # else it was only too long ago
                        self._give_up(last, why)
                late = False
        except Exception:
            # The turn does not depend on this, so it does not fail by it either.
            log.exception("the calls that keep the prompt warm ended")
        finally:
            if count or why:
                said: dict[str, object] = {
                    "session_id": self._session.id,
                    "model": last.request.model,
                    "calls": count,
                    "cost": round(spent, 6),
                    "ended": why or "the turn went on",
                }
                if self._worker_id is not None:
                    said["worker_id"] = self._worker_id
                log.info("kept the prompt warm", extra={"extra_fields": said})

    def _not_now(self, last: _Answered, used: float, cost: float, *, next_cost: float = 0.0) -> str:
        """Why no further call goes out, or nothing. *used*: when the last one ended.
        *cost*: what this pause's calls come to with the next one."""
        session = self._session
        if session.cancel_requested or session.stop_turn_requested:
            return "the turn was stopped"
        if _now() - used > LATE * last.seconds:
            return "too much time went by"
        if cost >= last.worth:
            return "reading the chat again costs no more"
        cap = session.boundary_config.caps.spend_usd
        if cap is not None and self._tracker.session_cost() >= cap:
            return "the spend cap is reached"
        if self._stop_reason is not None and (why := self._stop_reason(next_cost)):
            return why
        return ""

    async def _paid(self, last: _Answered, usage: Usage, ended: float) -> float:
        """Count what a small call took, as of the chat but not of its turn."""
        cost = self._tracker.record_off_turn(
            last.tier,
            usage,
            last.cfg,
            source=SOURCE,
            worker_id=self._worker_id,
            parent_call_id=self._parent_call_id,
        )
        self.spent += cost
        if self._on_cost is not None:
            await self._on_cost(cost)
        if self._worker_id is None and self._tracker.full_reads is not None:
            self._tracker.full_reads.answering(last.server, last.request.model, ended)
        await self._session.event_log.add(self._tracker.emit_cost_update(self._session.id))
        return cost

    def _give_up(self, last: _Answered, why: str) -> None:
        _OFF.add((last.server, last.request.model))
        log.warning(
            "this model's prompt is not kept warm any more until TST Desk starts again",
            extra={"extra_fields": {"model": last.request.model, "why": why}},
        )


def _known(usage: Usage) -> bool:
    return (usage.cached_prompt_tokens or 0) >= KNOWN * usage.prompt_tokens


@contextlib.asynccontextmanager
async def kept_warm(session: Session) -> AsyncIterator[None]:
    """Around whatever a turn waits for: its tools, the person, its workers."""
    keeper = session.cost_tracker.keep_warm if session.cost_tracker is not None else None
    if keeper is None:
        yield
        return
    async with keeper.while_waiting():
        yield
