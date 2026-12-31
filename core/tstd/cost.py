"""Cost and token accounting (TD-304).

Tracks every API call, computes cost from tier pricing, and aggregates
per turn, per session, and per day. Cache-read tokens are priced at the
cache rate, never the input rate.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import TYPE_CHECKING

from .net import is_private_or_loopback_url

if TYPE_CHECKING:
    from .config import ModelConfig, TierConfig
    from .keep_warm import KeepWarm
    from .last_request import FullReads
    from .protocol import CostUpdate
    from .provider import Usage
    from .router import TierName


@dataclass
class CallRecord:
    """A single API call with token usage and computed cost.

    ``cached_prompt_tokens`` carries the provider's own figure, or ``None``
    when the response reported none (TD-1811).  It is never inferred from
    the prompt's shape — a stable prefix is a reason to *expect* reuse, not
    evidence that any happened.
    """

    tier: str
    model: str
    prompt_tokens: int
    cached_prompt_tokens: int | None
    completion_tokens: int
    uncached_prompt_tokens: int
    prompt_cost: float
    cached_cost: float
    completion_cost: float
    cost: float
    timestamp: datetime = field(default_factory=datetime.now)
    # Empty for the parent loop. ``"worker"`` tags a TD-4602 child call
    # so usage/export can show worker-child spend on the parent ledger.
    source: str = ""
    # TD-5423: a child's call names its run and the delegate or workflow
    # call that started it, so the audit row and the usage export do too.
    worker_id: str | None = None
    parent_call_id: str | None = None
    # TD-5458: a remote model with no prices whose host reported no cost.
    # Its ``cost`` is 0 because nothing is known, not because it was free.
    unpriced: bool = False


# ── Cost computation ──────────────────────────────────────────────────


def billable_cached_tokens(cached: int | None) -> int:
    """Cached tokens to price, given what the provider reported (TD-1811).

    An unreported figure (``None``) bills as zero cached tokens — the whole
    prompt at the input rate.  That is the conservative direction: a
    provider that stays silent about reuse is one whose invoice we cannot
    assume was discounted, so the meter must not quietly under-state spend.
    It is a *pricing and ledger-storage* fallback only.  The audit column
    is an integer sum of billed reuse, so silence stores as ``0``.
    Nothing that reports cache *state* to the user (the turn log's
    ``cache_reported``, the stack badge,
    :attr:`CostTracker.last_cached_prompt_tokens`) may route through here.
    """
    return cached if cached is not None else 0


@dataclass(frozen=True)
class PromptBill:
    """One call's prompt side, split the way a provider bills it (TD-5280).

    ``uncached_tokens`` is every prompt token not read from cache, and it
    includes ``written_tokens``, the ones the provider stored in its cache
    on this call. ``prompt_cost`` covers all of ``uncached_tokens``: the
    written ones at the tier's cache-write price, the rest at its input
    price. Unrounded, so the parts sum to the total before rounding.
    """

    cached_tokens: int
    uncached_tokens: int
    written_tokens: int
    prompt_cost: float
    cached_cost: float


def prompt_bill(usage: Usage, tier_cfg: TierConfig) -> PromptBill:
    """Split *usage*'s prompt tokens into what each is charged at.

    A cache write is never counted for more tokens than were left after
    the cache reads, whatever the provider reported, so a malformed figure
    cannot make a call cost more than its whole prompt at the write price.
    With no ``cache_write_price`` on the tier a written token costs the
    input price, which is what every call cost before the field existed.
    """
    cached_tokens = billable_cached_tokens(usage.cached_prompt_tokens)
    uncached = max(0, usage.prompt_tokens - cached_tokens)
    written = min(uncached, max(0, usage.cache_write_tokens or 0))
    write_price = (
        tier_cfg.input_price if tier_cfg.cache_write_price is None else tier_cfg.cache_write_price
    )
    prompt_cost = ((uncached - written) * tier_cfg.input_price + written * write_price) / 1_000_000
    return PromptBill(
        cached_tokens=cached_tokens,
        uncached_tokens=uncached,
        written_tokens=written,
        prompt_cost=prompt_cost,
        cached_cost=cached_tokens * tier_cfg.cache_read_price / 1_000_000,
    )


def tier_unpriced(tier_cfg: TierConfig) -> bool:
    """True when *tier_cfg* cannot price a call itself (TD-5458).

    Every price is zero, the tier does not say it is ``free``, and its host
    is not loopback or a private network (your own machine or LAN, where $0
    is the truth). Such a tier's calls are unpriced unless the host reports
    what each one cost.
    """
    if tier_cfg.free or is_private_or_loopback_url(tier_cfg.base_url):
        return False
    prices = (
        tier_cfg.input_price,
        tier_cfg.output_price,
        tier_cfg.cache_read_price,
        tier_cfg.cache_write_price or 0.0,
    )
    return all(price == 0 for price in prices)


def call_unpriced(usage: Usage, tier_cfg: TierConfig) -> bool:
    """True when a call's cost is unknown: an unpriced tier and no reported cost."""
    if usage.reported_cost is not None:
        return False
    if usage.prompt_tokens + usage.completion_tokens <= 0:
        return False
    return tier_unpriced(tier_cfg)


def unpriced_slugs(config: ModelConfig) -> set[str]:
    """Slugs of every preset tier that cannot price its own calls (TD-5458)."""
    slugs: set[str] = set()
    for preset in config.presets.values():
        for tier_cfg in (preset.brain, preset.worker, preset.validator):
            if tier_cfg is not None and tier_cfg.slug and tier_unpriced(tier_cfg):
                slugs.add(tier_cfg.slug)
    return slugs


#: The tier fields that set what a call costs (TD-5468).
PRICE_FIELDS = ("input_price", "output_price", "cache_read_price", "cache_write_price", "free")


def _same_model(tier_cfg: TierConfig, tier: TierName, catalog: ModelConfig) -> TierConfig | None:
    """The catalog's entry for *tier_cfg*'s model on its host, or None.

    The chat's own entry and tier are tried first, then its backups and
    other tiers, then every other entry, so two entries pricing the same
    model differently each keep their own price.
    """

    def key(cfg: TierConfig) -> tuple[str | None, str]:
        return cfg.slug, cfg.base_url.rstrip("/")

    want = key(tier_cfg)
    if want[0] is None:
        return None
    ordered: list[str] = [catalog.active_preset] + [
        name for name in catalog.presets if name != catalog.active_preset
    ]
    for name in ordered:
        preset = catalog.presets.get(name)
        if preset is None:
            continue
        roles: list[tuple[str, TierConfig | None]] = [
            ("brain", preset.brain),
            ("worker", preset.worker),
            ("validator", preset.validator),
        ]
        roles.sort(key=lambda pair: pair[0] != tier)
        for _role, cfg in roles:
            if cfg is None:
                continue
            for candidate in (cfg, *cfg.fallbacks):
                if key(candidate) == want:
                    return candidate
    return None


def current_prices(tier_cfg: TierConfig, tier: TierName, catalog: ModelConfig) -> TierConfig:
    """*tier_cfg* with the prices *catalog* has now for its model on its host (TD-5468).

    Only the price fields change: the call already went to *tier_cfg*'s
    model and endpoint. A model the catalog no longer has keeps its own.
    """
    match = _same_model(tier_cfg, tier, catalog)
    if match is None:
        return tier_cfg
    update = {field: getattr(match, field) for field in PRICE_FIELDS}
    if all(getattr(tier_cfg, field) == value for field, value in update.items()):
        return tier_cfg
    return tier_cfg.model_copy(update=update)


def compute_call_cost(usage: Usage, tier_cfg: TierConfig) -> float:
    """Compute the dollar cost of a single API call.

    A cost the host reported (``usage.cost``, TD-5458) is what it billed,
    so it wins over the tier's prices.

    Args:
        usage: Token usage returned by the API.
        tier_cfg: Pricing for the tier used.

    Returns:
        Cost in dollars.
    """
    if usage.reported_cost is not None:
        return round(usage.reported_cost, 6)
    bill = prompt_bill(usage, tier_cfg)
    completion_cost = usage.completion_tokens * tier_cfg.output_price / 1_000_000

    return round(bill.prompt_cost + bill.cached_cost + completion_cost, 6)


def compute_call_details(usage: Usage, tier_cfg: TierConfig) -> dict[str, float]:
    """Return a breakdown of cost components for a call.

    Returns:
        Dict with keys: uncached_prompt_tokens, prompt_cost, cached_cost,
        completion_cost, total_cost.
    """
    bill = prompt_bill(usage, tier_cfg)
    return {
        "uncached_prompt_tokens": bill.uncached_tokens,
        "prompt_cost": round(bill.prompt_cost, 6),
        "cached_cost": round(bill.cached_cost, 6),
        "completion_cost": round(usage.completion_tokens * tier_cfg.output_price / 1_000_000, 6),
        "total_cost": compute_call_cost(usage, tier_cfg),
    }


# ── Cost tracker ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class PriorSpend:
    """What a chat spent before this loop started, from the audit store.

    JOURNEY1-14: each loop start built an empty tracker, so a restart (or an
    update, or a crash) gave every chat its full budget again and "this
    session" quietly meant "since the app started". A tracker that carries
    this keeps the meter and the spend cap going across restarts.
    """

    by_tier: dict[str, float] = field(default_factory=dict)
    tokens: int = 0
    today_cost: float = 0.0
    today_tokens: int = 0
    classifier_cost: float = 0.0
    #: Calls with tokens and a cost of 0, per model (TD-5458). Whether they
    #: were unpriced is the current catalog's call: a model whose tier has
    #: no prices and is not free.
    zero_cost_by_model: dict[str, int] = field(default_factory=dict)
    # The local day ``today_*`` counted; past midnight they no longer count.
    day: date = field(default_factory=date.today)

    @property
    def total(self) -> float:
        return sum(self.by_tier.values())


class CostTracker:
    """Per-session cost tracker.

    Records every API call, computes cost from tier pricing, and
    aggregates per turn, per session, and per day.

    Usage::

        tracker = CostTracker(config)
        tracker.begin_turn()
        cost = tracker.record("brain", usage, config.tier("brain"))
        update = tracker.emit_cost_update(session_id="...")
    """

    def __init__(self, config: ModelConfig) -> None:
        self._config = config
        self._calls: list[CallRecord] = []
        self._turn_calls: list[CallRecord] = []
        self._classifier_calls: list[CallRecord] = []
        self._session_start = datetime.now()
        self._listeners: list[Callable[[CallRecord, bool], None]] = []
        self._prior = PriorSpend()
        # TD-5468: the catalog a Settings change last brought, for prices only.
        self._prices: ModelConfig | None = None
        #: TD-5588: what the provider read again and why. The chat's loop sets it.
        self.full_reads: FullReads | None = None
        # The chat's last request, for the calls that keep it remembered (TD-5596).
        self.keep_warm: KeepWarm | None = None

    def carry(self, prior: PriorSpend) -> None:
        """Count what this chat spent before this loop started (JOURNEY1-14)."""
        self._prior = prior

    def bind_config(self, config: ModelConfig) -> None:
        """Use a new catalog snapshot after a session preset switch (TD-1721)."""
        self._config = config

    def bind_prices(self, catalog: ModelConfig) -> None:
        """Price the next calls from *catalog* (TD-5468).

        A price set in Settings reaches an open chat at once, even mid-turn:
        each call keeps its model and endpoint and takes the price *catalog*
        has for them. Calls already recorded keep the cost they had.
        """
        self._prices = catalog

    # ── Recording ────────────────────────────────────────────────────

    def add_listener(self, listener: Callable[[CallRecord, bool], None]) -> None:
        """Register a sink called with ``(record, is_classifier)`` after
        every recorded call.

        This is the audit trail's feed (TD-902): every model call passes
        through this tracker, so one listener here guarantees the audit
        store sees them all without the loop knowing the store exists.
        Listeners must be fast and non-blocking — they run inside the
        agent loop.
        """
        self._listeners.append(listener)

    def _notify(self, record: CallRecord, is_classifier: bool) -> None:
        for listener in self._listeners:
            listener(record, is_classifier)

    def begin_turn(self) -> None:
        """Start a new turn. Resets the turn-level accumulator.

        Called once per *turn*, never per provider call: a turn that makes
        a tool call spends several calls, and resetting between them makes
        every ``turn_*`` aggregate report the last leg (TD-1806).  Only
        ``_turn_calls`` is reset — the session ledger, the classifier
        ledger and :attr:`last_cached_prompt_tokens` all read ``_calls``
        and are unaffected by where this is called.
        """
        self._turn_calls = []

    def go_on_from(self, before: CallRecord) -> None:
        """The turn goes on after a restart (TD-5587): *before* is what it had used, which
        the session and the day have already (``carry``)."""
        self._turn_calls.append(before)

    def turn_words(self) -> tuple[int, int, int | None]:
        """The turn's prompt tokens, its completion tokens, and the cached ones if told."""
        calls = self._turn_calls
        cached = self.turn_cached_tokens() if self.turn_cache_reported() else None
        return (
            sum(c.prompt_tokens for c in calls),
            sum(c.completion_tokens for c in calls),
            cached,
        )

    def record(
        self,
        tier: TierName,
        usage: Usage,
        cfg: TierConfig | None = None,
        source: str = "",
        worker_id: str | None = None,
        parent_call_id: str | None = None,
    ) -> float:
        """Record an API call and return its dollar cost.

        Args:
            tier: The tier that handled the call.
            usage: Token usage from the API response.
            cfg: The tier config with pricing. If ``None``, looked up
                from the model config's active preset.
            source: Optional origin tag. Empty for the parent loop;
                ``"worker"`` for a TD-4602 child call.
            worker_id: A child's run (TD-5423); ``None`` for the parent loop.
            parent_call_id: The delegate or workflow call that started it.

        Returns:
            The computed cost of this call in dollars.
        """
        record, cost = self._build_record(tier, usage, cfg, source=source)
        record.worker_id = worker_id
        record.parent_call_id = parent_call_id
        self._calls.append(record)
        self._turn_calls.append(record)
        self._notify(record, is_classifier=False)
        return cost

    def prices_now(self, tier: TierName, cfg: TierConfig | None = None) -> TierConfig:
        """*cfg*, or *tier*'s own entry, with the prices the catalog has now (TD-5468)."""
        tier_cfg = cfg or self._config.tier(tier)
        return tier_cfg if self._prices is None else current_prices(tier_cfg, tier, self._prices)

    def price_of_reading_again(
        self, tier: TierName, usage: Usage, cfg: TierConfig | None = None
    ) -> float:
        """What each token of *usage*'s call that was not remembered cost more than one
        that was (TD-5588), in dollars."""
        tier_cfg = self.prices_now(tier, cfg)
        bill = prompt_bill(usage, tier_cfg)
        if not bill.uncached_tokens:
            return 0.0
        read = bill.prompt_cost / bill.uncached_tokens
        return max(0.0, read - tier_cfg.cache_read_price / 1_000_000)

    def record_off_turn(
        self,
        tier: TierName,
        usage: Usage,
        cfg: TierConfig | None = None,
        source: str = "",
        worker_id: str | None = None,
        parent_call_id: str | None = None,
    ) -> float:
        """Record a worker (or other) call that is not a user turn.

        Distill (TD-2301) is a session-end completion: it uses worker
        pricing and the session ledger, and must not move ``turn_cost``.
        """
        record, cost = self._build_record(tier, usage, cfg, source=source)
        record.worker_id = worker_id
        record.parent_call_id = parent_call_id
        self._calls.append(record)
        self._notify(record, is_classifier=False)
        return cost

    def record_classifier(
        self,
        tier: TierName,
        usage: Usage,
        cfg: TierConfig | None = None,
        source: str = "",
    ) -> float:
        """Record a decision-classifier API call, tracked separately.

        Classifier calls (TD-703) are accounted apart from the turn/session
        totals so the ambiguity fallback is visible on its own breakdown
        line rather than folded into main-loop cost.
        """
        record, cost = self._build_record(tier, usage, cfg, source=source)
        self._classifier_calls.append(record)
        self._notify(record, is_classifier=True)
        return cost

    def record_classifier_amount(self, connector: str, model: str, cost: float) -> float:
        """Record a classifier spend that is already a dollar amount.

        A hosted judgment connector does not have a tier price.  The
        amount stays on the classifier line (``source`` is the connector
        name) and out of the turn total.  Token counts stay zero when
        the connector did not report any.
        """
        amount = round(max(0.0, cost), 6)
        record = CallRecord(
            tier="worker",
            model=model or connector,
            prompt_tokens=0,
            cached_prompt_tokens=0,
            completion_tokens=0,
            uncached_prompt_tokens=0,
            prompt_cost=0.0,
            cached_cost=0.0,
            completion_cost=0.0,
            cost=amount,
            source=connector,
        )
        self._classifier_calls.append(record)
        self._notify(record, is_classifier=True)
        return amount

    def _build_record(
        self,
        tier: TierName,
        usage: Usage,
        cfg: TierConfig | None = None,
        source: str = "",
    ) -> tuple[CallRecord, float]:
        """Build a CallRecord for *usage* and compute its dollar cost."""
        tier_cfg = self.prices_now(tier, cfg)
        cost = compute_call_cost(usage, tier_cfg)
        bill = prompt_bill(usage, tier_cfg)
        uncached = bill.uncached_tokens
        prompt_cost = round(bill.prompt_cost, 6)
        cached_cost = round(bill.cached_cost, 6)
        completion_cost = round(usage.completion_tokens * tier_cfg.output_price / 1_000_000, 6)

        record = CallRecord(
            tier=tier,
            model=tier_cfg.require_slug(),
            prompt_tokens=usage.prompt_tokens,
            cached_prompt_tokens=usage.cached_prompt_tokens,
            completion_tokens=usage.completion_tokens,
            uncached_prompt_tokens=uncached,
            prompt_cost=prompt_cost,
            cached_cost=cached_cost,
            completion_cost=completion_cost,
            cost=cost,
            source=source,
            unpriced=call_unpriced(usage, tier_cfg),
        )
        return record, cost

    # ── Aggregation ──────────────────────────────────────────────────

    def turn_cost(self) -> float:
        """Total cost of the current turn (dollars)."""
        return round(sum(c.cost for c in self._turn_calls), 6)

    def turn_tokens(self) -> int:
        """Total tokens consumed in the current turn."""
        return sum(c.prompt_tokens + c.completion_tokens for c in self._turn_calls)

    def turn_cached_tokens(self) -> int:
        """Cached prompt tokens the provider reported this turn.

        Calls that reported no figure contribute nothing, so this is a sum
        of reported reuse — never a sum that includes an assumed one.
        """
        return sum(billable_cached_tokens(c.cached_prompt_tokens) for c in self._turn_calls)

    @property
    def cache_observed(self) -> bool:
        """Whether any main-loop call has come back yet (TD-1811).

        Splits "no data" from "the provider had nothing to say about
        cache": both leave :attr:`last_cached_prompt_tokens` at ``None``,
        and only this tells the two apart.  Without it a fresh session and
        a session running on an engine that never reports reuse render
        identically, and the user cannot tell which one they are looking
        at.
        """
        return bool(self._calls)

    @property
    def last_cached_prompt_tokens(self) -> int | None:
        """Cached prompt tokens the provider reported on the last call.

        ``None`` in two cases, told apart by :attr:`cache_observed`: no
        main-loop call has landed yet, or the last one reported no cached
        figure at all.  Never ``0`` on the strength of a missing field —
        cache state is a provider-side fact and an absent one stays
        unknown (TD-1811).  Read across turns (not reset by
        ``begin_turn``): the inspector's "currently cached" signal is
        about the last observed call (TD-1201).  Classifier calls are
        excluded — they don't carry the steering block.
        """
        if not self._calls:
            return None
        return self._calls[-1].cached_prompt_tokens

    @property
    def last_prompt_tokens(self) -> int | None:
        """All prompt tokens of the call ``last_cached_prompt_tokens`` is about (TD-5582)."""
        return self._calls[-1].prompt_tokens if self._calls else None

    def turn_uncached_tokens(self) -> int:
        """Total uncached prompt tokens in the current turn."""
        return sum(c.uncached_prompt_tokens for c in self._turn_calls)

    def turn_cache_ratio(self) -> float:
        """Share of this turn's prompt tokens the provider reported as reused.

        ``0.0`` when the provider reported no reuse *and* when it reported
        nothing — a ratio is a claim about money saved, and there is no
        saving to claim in either case.  ``0.0`` too when the turn consumed
        no prompt tokens at all.  Turn-scoped, so a previous turn's hit
        rate can never be carried into one that had none.
        """
        total = sum(c.prompt_tokens for c in self._turn_calls)
        cached = self.turn_cached_tokens()
        return cached / total if total > 0 else 0.0

    def turn_cache_reported(self) -> bool:
        """Whether any call *this turn* carried a cache figure (TD-1814).

        Pair of :meth:`turn_cache_ratio`.  ``last_cached_prompt_tokens``
        is the last *session* call and is not reset by ``begin_turn``, so
        it cannot stand next to a turn-scoped ratio — a silent turn after
        a reporting one would otherwise log ``cache_reported: true``.
        """
        return any(c.cached_prompt_tokens is not None for c in self._turn_calls)

    def session_cost(self) -> float:
        """Total cost of this session (dollars)."""
        return round(self._prior.total + sum(c.cost for c in self._calls), 6)

    def cost_by_tier(self) -> dict[str, float]:
        """Session spend per tier (dollars), tiers with spend only (TD-1006).

        Classifier calls are excluded — they surface via
        :meth:`classifier_cost`.
        """
        by_tier: dict[str, float] = dict(self._prior.by_tier)
        for c in self._calls:
            by_tier[c.tier] = by_tier.get(c.tier, 0.0) + c.cost
        return {tier: round(cost, 6) for tier, cost in by_tier.items()}

    def unpriced_models(self) -> list[str]:
        """Models this session called whose cost is unknown (TD-5458), sorted."""
        models = {c.model for c in self._calls if c.unpriced}
        catalog = unpriced_slugs(self._prices or self._config)
        models |= {m for m, n in self._prior.zero_cost_by_model.items() if n > 0 and m in catalog}
        return sorted(models)

    def unpriced_calls(self) -> int:
        """Calls this session made whose cost is unknown (TD-5458).

        This run's are flagged when made; earlier runs' are the zero-cost
        calls to a model the current catalog cannot price.
        """
        catalog = unpriced_slugs(self._prices or self._config)
        prior = sum(n for m, n in self._prior.zero_cost_by_model.items() if m in catalog)
        return prior + sum(1 for c in self._calls if c.unpriced)

    def session_tokens(self) -> int:
        """Total tokens consumed in this session."""
        return self._prior.tokens + sum(c.prompt_tokens + c.completion_tokens for c in self._calls)

    def day_cost(self) -> float:
        """Total cost of calls made today (dollars)."""
        today = date.today()
        carried = self._prior.today_cost if self._prior.day == today else 0.0
        return round(
            carried + sum(c.cost for c in self._calls if c.timestamp.date() == today),
            6,
        )

    def day_tokens(self) -> int:
        """Total tokens consumed today."""
        today = date.today()
        carried = self._prior.today_tokens if self._prior.day == today else 0
        return carried + sum(
            c.prompt_tokens + c.completion_tokens
            for c in self._calls
            if c.timestamp.date() == today
        )

    # ── Classifier cost (TD-703) ─────────────────────────────────────

    def classifier_cost(self) -> float:
        """Total cost of decision-classifier worker calls (dollars)."""
        return round(self._prior.classifier_cost + sum(c.cost for c in self._classifier_calls), 6)

    def classifier_call_count(self) -> int:
        """Number of decision-classifier worker calls made."""
        return len(self._classifier_calls)

    # ── Emission ─────────────────────────────────────────────────────

    def emit_cost_update(self, session_id: str) -> CostUpdate:
        """Build a ``CostUpdate`` event for the current state.

        Args:
            session_id: The session to stamp on the event.

        Returns:
            A ``CostUpdate`` event with turn, session, and day costs.
        """
        from .protocol import CostUpdate

        return CostUpdate(
            session_id=session_id,
            turn_cost=self.turn_cost(),
            session_cost=self.session_cost(),
            total_cost=self.day_cost(),
            classifier_cost=self.classifier_cost(),
            cost_by_tier=self.cost_by_tier(),
            unpriced_calls=self.unpriced_calls(),
            unpriced_models=self.unpriced_models(),
            full_reads=self.full_reads.lines() if self.full_reads is not None else [],
            seq=1,  # overwritten by the event log
        )

    # ── Inspection ───────────────────────────────────────────────────

    @property
    def calls(self) -> list[CallRecord]:
        """All calls recorded by this tracker."""
        return list(self._calls)

    def summary(self) -> dict[str, float | int]:
        """Return a snapshot of the tracker's state."""
        return {
            "turn_cost": self.turn_cost(),
            "turn_tokens": self.turn_tokens(),
            "turn_cache_ratio": round(self.turn_cache_ratio(), 4),
            "session_cost": self.session_cost(),
            "session_tokens": self.session_tokens(),
            "day_cost": self.day_cost(),
            "day_tokens": self.day_tokens(),
            "call_count": len(self._calls),
            "classifier_cost": self.classifier_cost(),
            "classifier_call_count": self.classifier_call_count(),
        }
