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

1. A refused request that carried images teaches an image budget per
   model: ``LEARNED_SHARE`` of the bytes its images took (TD-5480). The
   images are fitted to it (:func:`tstd.image_fit.fit_images`): the older
   ones made smaller in one step (TD-5556), then the newest two and those
   the model has not answered yet, and only if that is not enough the
   oldest dropped, never the newest two, so the model can still compare a
   before and an after.
2. A refusal with no images, one where fitting changed nothing, and the
   second refusal in any case budget for ``LEARNED_SHARE`` of the refused
   request's estimated tokens on that model, so compaction and the
   in-turn trim fit the prompt under it. A request refused for the larger
   reply limit it asked for (TD-5233) teaches ``LEARNED_SHARE`` of both
   together, so a short chat does not end up with a window as small as
   itself. A later refusal also takes the image budget down to that share of
   itself, or of the images sent if they took more.

Both are applied before each call, through :meth:`SizeLimits.tier` and
:meth:`SizeLimits.image_budget`, so every later request shrinks before it
is sent instead of after the next refusal: a new full-size screenshot
makes older ones smaller, it does not go over again. The messages are
changed in place: the shrunk conversation is the one the session saves.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Final

from .compaction import THRESHOLD_FRACTION, estimate_tokens
from .config import TierConfig
from .context.tokens import TokenCounter
from .image_fit import fit_images, image_bytes
from .provider import ChatMessage, ToolDefinition

#: The error codes a host answers with when the request is too big for it.
SIZE_REFUSALS: Final = frozenset({"context_overflow", "context_length_exceeded"})
#: Shrink-and-resend attempts per user turn before the turn fails.
MAX_SIZE_RETRIES: Final = 2
#: Share of a refused request's estimated tokens, and of its image bytes,
#: the session budgets for.
LEARNED_SHARE: Final = 0.75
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
    session now budgets for on it. ``image_budgets`` maps a model to the
    most bytes of images a request to it carries (TD-5480).
    """

    windows: dict[str, int] = field(default_factory=dict)
    image_budgets: dict[str, int] = field(default_factory=dict)

    def tier(self, tier: TierConfig) -> TierConfig:
        """*tier* with its window lowered to the learned one, if smaller."""
        learned = self.windows.get(model_key(tier))
        if learned is None or learned >= tier.context_window:
            return tier
        return tier.model_copy(update={"context_window": learned})

    def image_budget(self, tier: TierConfig) -> int | None:
        """The image bytes a request to *tier* may carry, or None before any refusal."""
        return self.image_budgets.get(model_key(tier))

    def learn_image_budget(self, tier: TierConfig, refused_bytes: int) -> int:
        """Budget images at ``LEARNED_SHARE`` of a refused request's. Returns the budget.

        A later refusal takes that share of the budget itself when the request
        carried less: after a step that made the older images smaller at once
        (TD-5556) it carries far less, and a share of that would leave no room
        for one new screenshot. It only ever goes down.
        """
        key = model_key(tier)
        known = self.image_budgets.get(key)
        learned = int(max(refused_bytes, known or 0) * LEARNED_SHARE)
        if known is not None:
            learned = min(known, learned)
        self.image_budgets[key] = learned
        return learned

    def learn_window(self, tier: TierConfig, refused_tokens: int, reply_room: int = 0) -> int:
        """Budget the model at ``LEARNED_SHARE`` of a refused request. Returns the window.

        The window is chosen so its compaction budget (``budget_threshold``)
        lands on that share. *reply_room* is the ``max_tokens`` the request
        asked for: one well above the tier's own was refused for that room
        too, so the window is at least the share of both. It only ever goes
        down, and never above the configured window.
        """
        budget = max(MIN_LEARNED_BUDGET, int(refused_tokens * LEARNED_SHARE))
        window = tier.max_output_tokens + math.ceil(budget / THRESHOLD_FRACTION)
        if reply_room > tier.max_output_tokens:
            window = max(window, int((refused_tokens + reply_room) * LEARNED_SHARE))
        key = model_key(tier)
        learned = min(self.windows.get(key, tier.context_window), tier.context_window, window)
        self.windows[key] = learned
        return learned


@dataclass(frozen=True)
class SizeStep:
    """What one shrink did, for the timeline and the log."""

    attempt: int
    images_shrunk: int
    images_removed: int
    image_budget: int | None
    learned_window: int | None
    tokens_before: int


async def shrink_after_refusal(
    messages: list[ChatMessage],
    tier: TierConfig,
    counter: TokenCounter,
    tools: Sequence[ToolDefinition] | None,
    limits: SizeLimits,
    attempt: int,
    reply_room: int = 0,
    stopping: Callable[[], bool] = lambda: False,
) -> SizeStep:
    """Shrink *messages* in place after the host refused them as too big.

    Images go first: screenshots are the usual reason, and the token
    estimate cannot see them. A request with images learns an image budget
    from the bytes they took and is fitted to it. A first attempt that
    could not change the images, and every second attempt, also learn a
    window from the refused size and the *reply_room* asked for next to it;
    the next ``_fit_prompt`` then compacts and trims to it. A first attempt
    that *stopping* ended says nothing about the window.
    """
    tokens_before, _ = estimate_tokens(messages, counter, tools)
    sent = image_bytes(messages)
    budget: int | None = None
    shrunk = removed = 0
    if sent:
        budget = limits.learn_image_budget(tier, sent)
        fit = await fit_images(messages, budget, stopping)
        shrunk, removed = fit.shrunk, fit.dropped
    learned = None
    if attempt >= 2 or not (shrunk or removed or stopping()):
        learned = limits.learn_window(tier, tokens_before, reply_room)
    return SizeStep(attempt, shrunk, removed, budget, learned, tokens_before)
