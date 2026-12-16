"""Recover when a model's host refuses a request as too big (TD-5456).

A host refuses a request it cannot take in two ways: an HTTP 400 that names
its context window (``context_overflow``) and an HTTP 413 for a body over its
size limit (``context_length_exceeded``). Either one used to end the turn, and
the oversized conversation it left behind failed every later message the same
way. A chat full of full-size screenshots hit the 413 while its token count
was well inside the configured window: the estimate counts text only, so
images never moved the budget.

Now the loop shrinks the request and sends it again, ``MAX_SIZE_RETRIES``
times at most, and the session keeps what each refusal taught it:

1. A refused request that carried more than one image keeps only the newest
   (``IMAGES_AFTER_REFUSAL``) from then on, for the rest of the session.
2. Otherwise, and on the second refusal in any case, the session budgets
   for ``LEARNED_SHARE`` of the refused request's estimated tokens on that
   model, so compaction and the in-turn trim fit the prompt under it. The
   second refusal also drops every image still in the prompt.

Both are applied through :meth:`SizeLimits.tier` and :meth:`SizeLimits.images`
before each call, so every later request shrinks before it is sent instead of
after the next refusal. The messages are trimmed in place: the shrunk
conversation is the one the session saves.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

from .compaction import THRESHOLD_FRACTION, estimate_tokens
from .config import TierConfig
from .context.tokens import TokenCounter
from .prompt_images import cap_prompt_images
from .provider import ChatMessage, ToolDefinition

#: The error codes a host answers with when the request is too big for it.
SIZE_REFUSALS: Final = frozenset({"context_overflow", "context_length_exceeded"})
#: Shrink-and-resend attempts per user turn before the turn fails.
MAX_SIZE_RETRIES: Final = 2
#: Share of a refused request's estimated tokens the session budgets for.
LEARNED_SHARE: Final = 0.75
#: Images a session keeps per request once one carrying more was refused.
IMAGES_AFTER_REFUSAL: Final = 1
#: A learned budget never goes below this, so one odd refusal cannot
#: leave a session unable to hold its own system prompt.
MIN_LEARNED_BUDGET: Final = 4096


def model_key(tier: TierConfig) -> str:
    """One model on one host: what a learned window belongs to."""
    return f"{tier.base_url or ''}|{tier.slug or ''}"


def count_images(messages: Sequence[ChatMessage]) -> int:
    """``image_url`` parts across *messages*."""
    total = 0
    for message in messages:
        if isinstance(message.content, list):
            total += sum(
                1
                for part in message.content
                if isinstance(part, dict) and part.get("type") == "image_url"
            )
    return total


@dataclass
class SizeLimits:
    """What size refusals taught this session.

    ``windows`` maps a model (:func:`model_key`) to the context window the
    session now budgets for on it. ``image_cap`` is the most images a request
    keeps, or ``None`` before any refusal involved images.
    """

    windows: dict[str, int] = field(default_factory=dict)
    image_cap: int | None = None

    def tier(self, tier: TierConfig) -> TierConfig:
        """*tier* with its window lowered to the learned one, if smaller."""
        learned = self.windows.get(model_key(tier))
        if learned is None or learned >= tier.context_window:
            return tier
        return tier.model_copy(update={"context_window": learned})

    def images(self, configured: int) -> int:
        """The image cap to apply: the configured one, or the learned one if lower.

        A configured cap below zero is unlimited, so a learned cap replaces it.
        """
        if self.image_cap is None:
            return configured
        if configured < 0:
            return self.image_cap
        return min(configured, self.image_cap)

    def learn_window(self, tier: TierConfig, refused_tokens: int) -> int:
        """Budget the model at ``LEARNED_SHARE`` of a refused request. Returns the window.

        The window is chosen so its compaction budget (``budget_threshold``)
        lands on that share. It only ever goes down, and never above the
        configured window.
        """
        budget = max(MIN_LEARNED_BUDGET, int(refused_tokens * LEARNED_SHARE))
        window = tier.max_output_tokens + math.ceil(budget / THRESHOLD_FRACTION)
        key = model_key(tier)
        learned = min(self.windows.get(key, tier.context_window), tier.context_window, window)
        self.windows[key] = learned
        return learned


@dataclass(frozen=True)
class SizeStep:
    """What one shrink did, for the timeline and the log."""

    attempt: int
    images_removed: int
    learned_window: int | None
    tokens_before: int


def shrink_after_refusal(
    messages: list[ChatMessage],
    tier: TierConfig,
    counter: TokenCounter,
    tools: Sequence[ToolDefinition] | None,
    limits: SizeLimits,
    attempt: int,
) -> SizeStep:
    """Shrink *messages* in place after the host refused them as too big.

    The first attempt drops all but the newest image when the request had
    more than one: screenshots are the usual reason, and the token estimate
    cannot see them. Otherwise it learns a window from the refused size. The
    second attempt drops every image and learns from the size again. The
    next ``_fit_prompt`` then compacts and trims to the learned window.
    """
    tokens_before, _ = estimate_tokens(messages, counter, tools)
    images = count_images(messages)
    if attempt == 1 and images > IMAGES_AFTER_REFUSAL:
        removed = cap_prompt_images(messages, IMAGES_AFTER_REFUSAL)
        limits.image_cap = limits.images(IMAGES_AFTER_REFUSAL)
        return SizeStep(attempt, removed, None, tokens_before)
    removed = cap_prompt_images(messages, 0) if attempt >= 2 else 0
    if images:
        limits.image_cap = limits.images(IMAGES_AFTER_REFUSAL)
    learned = limits.learn_window(tier, tokens_before)
    return SizeStep(attempt, removed, learned, tokens_before)
