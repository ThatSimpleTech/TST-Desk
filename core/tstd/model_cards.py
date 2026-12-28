"""Refresh a tier's prices and limits from its host's model card (TD-5185).

A tier's prices, context window and output cap are config, typed by hand.
They go stale, and a wrong or zero price makes the cost meter lie. Most
hosted endpoints publish them: OpenRouter's ``/models`` lists per-token
prices, the context length and the output cap for every model. This module
asks the host a tier already talks to for that list, finds the tier's
slug in it, and works out which config values to replace. The slug matches
whatever its capitals (TD-5197): a tier saved as ``Acme-large`` takes the
card of a listed ``acme-large``, and the host's spelling is written back.

Runs on a user action (saving a tier's slug, or Refresh in Settings) and,
unless ``model_refresh.auto`` is off, in the background a little after the
daemon starts and then every ``model_refresh.every_hours`` (TD-5197).
Never on a chat turn, and the chat loop never reads a card: it keeps
reading config, so a host that is down never stalls a turn.

What it will not do, each a way a guess would land in config:

- pick a nearby model when the slug is not listed (only the capitals may
  differ);
- write zeros, or anything, for a field the card does not carry;
- replace a loopback tier's ``context_window`` with the model's ceiling.
  A local server serves what it was started with, often far less. Only a
  window the server says it serves (vLLM's ``max_model_len``, llama.cpp's
  ``meta.n_ctx``, a gateway's ``max_input_tokens``) replaces it (TD-5189);
  otherwise the hand-set number is the truth;
- price a backup from its primary's card or the other way round. Each entry
  is refreshed from its own slug at its own host (TD-5120).

Each list fetched here also tells ``model_vision`` which models take images
(TD-5435). That answer is not written to config: a tier with no ``vision``
line follows it, and one that has the line keeps it. ``check_vision`` asks
one tier's host for the same list for that alone, when an image was refused
before the host had ever been asked.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

from .config import (
    TIER_NAMES,
    ConfigError,
    ModelConfig,
    PromptCachingRule,
    TierConfig,
    is_loopback_url,
    resolve_base_url,
    resolve_credential_id,
)
from .key_hosts import key_refusal
from .keychain import KeychainError
from .late import httpx
from .model_setup import default_max_output, list_endpoint_models
from .model_vision import process_vision_store
from .prompt_caching import cache_prices, find_rule, list_api
from .protocol import EndpointModel, EndpointModels
from .wires import ModelApi

CardStatus = Literal["ok", "not_listed", "no_pricing", "fetch_failed", "no_slug", "write_failed"]

# Every field a card can set. Prices are dollars per million tokens, the
# unit config stores.
CardValues = dict[str, float | int | str]

KeyReader = Callable[[str], Awaitable[str | None]]


@dataclass(frozen=True)
class CardTarget:
    """One tier, or one backup of a tier, to refresh."""

    preset: str
    tier: str
    fallback: int | None
    config: TierConfig

    @property
    def label(self) -> str:
        where = f"presets.{self.preset}.{self.tier}"
        return where if self.fallback is None else f"{where}.fallbacks[{self.fallback}]"


@dataclass
class CardResult:
    """What a refresh found for one target and which values it would write."""

    target: CardTarget
    status: CardStatus
    host: str
    detail: str | None = None
    values: CardValues = field(default_factory=dict)


def card_values(
    tier: TierConfig,
    card: EndpointModel,
    *,
    loopback: bool,
    rule: PromptCachingRule | None = None,
) -> CardValues:
    """The config values *card* sets for *tier*. A field the card lacks is absent.

    ``context_window`` comes from the card only off loopback. The card's
    output cap is a ceiling, not a setting: it only ever lowers
    ``max_output_tokens``, never raises it. ``max_output_tokens`` goes out as
    every request's ``max_tokens`` and is reserved out of the compaction
    budget, and OpenRouter refuses a request whose ``max_tokens`` the balance
    cannot cover, so copying a 900k ceiling would cost every turn. It is also
    taken only when smaller than the context length and the window the tier
    will have, so window minus output reservation stays positive.

    *rule* is the model's ``prompt_caching`` rule: where the card has no
    cache prices, its shares of the input price stand in (TD-5526).
    """
    values: CardValues = {**_cache_shares(tier, card, rule)}
    if card.input_price is not None:
        values["input_price"] = card.input_price
    if card.output_price is not None:
        values["output_price"] = card.output_price
    if card.cache_read_price is not None:
        values["cache_read_price"] = card.cache_read_price
    if card.cache_write_price is not None:
        values["cache_write_price"] = card.cache_write_price
    window = tier.context_window
    # TD-5189: a served window is taken on loopback too; a ceiling is not.
    taken = card.served_window if loopback else card.context_window
    if taken is not None:
        values["context_window"] = taken
        window = taken
    cap = card.max_output_tokens
    reply = tier.max_output_tokens
    if (
        cap is not None
        and card.context_window is not None
        and cap < card.context_window
        and cap < window
    ):
        # Allow refresh to raise stale low caps up to a sensible 64k ceiling
        # (still keeping room for context), while always enforcing a lower cap.
        bounded = min(cap, 65536)
        if cap < tier.max_output_tokens:
            values["max_output_tokens"] = cap
            reply = cap
        elif bounded * 2 < window and bounded > tier.max_output_tokens:
            values["max_output_tokens"] = bounded
            reply = bounded
    # TD-5189: a small served window (llama.cpp started with a short -c) must
    # still leave room past the reply reservation, as Settings requires.
    if reply * 2 >= window:
        values["max_output_tokens"] = default_max_output(int(window))
    return values


def _cache_shares(
    tier: TierConfig, card: EndpointModel, rule: PromptCachingRule | None
) -> dict[str, float]:
    """Cache prices by *rule*, for the ones nobody has set.

    Add a model writes the input price, or 0 when it knows none, as the
    price of a cached token. Any other number is the person's own.
    """
    price = tier.input_price if card.input_price is None else card.input_price
    shares = cache_prices(rule, price) if price else {}
    if tier.cache_read_price not in (0, tier.input_price):
        shares.pop("cache_read_price", None)
    if tier.cache_write_price is not None:
        shares.pop("cache_write_price", None)
    return shares


def changed_values(tier: TierConfig, values: CardValues) -> CardValues:
    """Only the values that differ from what *tier* has now."""
    return {key: value for key, value in values.items() if getattr(tier, key) != value}


def targets(config: ModelConfig, preset: str, tier: str | None = None) -> list[CardTarget]:
    """*preset*'s tiers (or the one named) and each one's backups."""
    entry = config.presets.get(preset)
    if entry is None:
        raise ConfigError(
            f"Unknown preset {preset!r}; declared presets: {', '.join(sorted(config.presets))}"
        )
    if tier is not None and tier not in TIER_NAMES:
        raise ConfigError(f"Unknown tier {tier!r}; tiers are: {', '.join(TIER_NAMES)}")
    names = [tier] if tier is not None else list(TIER_NAMES)
    found: list[CardTarget] = []
    # An ``engine: grok`` entry may name no model (TD-5239): nothing to refresh.
    own = entry.tier_map()
    for name in names:
        if name not in own:
            continue
        tier_cfg: TierConfig = own[name]
        found.append(CardTarget(preset, name, None, tier_cfg))
        found.extend(
            CardTarget(preset, name, index, backup)
            for index, backup in enumerate(tier_cfg.fallbacks)
        )
    return found


def match(
    target: CardTarget,
    host: str,
    listing: EndpointModels,
    rule: PromptCachingRule | None = None,
) -> CardResult:
    """Turn one host's list into the result for *target*."""
    slug = target.config.slug
    if slug is None:
        return CardResult(target, "no_slug", host, "No model is named, so there is no card.")
    if listing.error is not None:
        return CardResult(target, "fetch_failed", host, listing.error)
    card = _listed(listing, slug)
    if card is None:
        return CardResult(target, "not_listed", host, f"{host} does not list {slug}.")
    values = card_values(target.config, card, loopback=is_loopback_url(host), rule=rule)
    if card.id != slug:
        # TD-5197: the same model typed with other capitals. The host's own
        # spelling goes back into config, so the request names it exactly.
        values["slug"] = card.id
    if card.input_price is None and card.output_price is None:
        return CardResult(
            target, "no_pricing", host, f"{host} publishes no price for {slug}.", values
        )
    return CardResult(target, "ok", host, None, values)


def _listed(listing: EndpointModels, slug: str) -> EndpointModel | None:
    """The row for *slug*: its exact spelling first, then any capitals (TD-5197).

    Nothing looser: a prefix, a suffix or a near name is a different model.
    """
    exact = next((row for row in listing.models if row.id == slug), None)
    if exact is not None:
        return exact
    wanted = slug.strip().casefold()
    return next((row for row in listing.models if row.id.strip().casefold() == wanted), None)


async def refresh_cards(
    config: ModelConfig,
    wanted: list[CardTarget],
    read_key: KeyReader,
    *,
    client: httpx.AsyncClient | None = None,
    forget_silent: bool = False,
) -> list[CardResult]:
    """Fetch each host's list once and match every target against it.

    The key sent is the one the tier itself sends, and only to the host the
    tier itself calls, checked against the saved-key rule (TD-5182). What
    each list says about image input goes to the vision store (TD-5435);
    *forget_silent* (the person's own Refresh) lets a row that no longer
    says replace an earlier answer. A target whose host failed, or whose list
    does not name it, is remembered as such, so an image refused for it does
    not ask again.
    """
    listings: dict[tuple[str, str | None, ModelApi], EndpointModels] = {}
    results: list[CardResult] = []
    for target in wanted:
        host = resolve_base_url(config, target.config).rstrip("/")
        if target.config.slug is None:
            results.append(match(target, host, EndpointModels(base_url=host)))
            continue
        credential = resolve_credential_id(target.config, config)
        api = list_api(config, host, target.config)
        key = (host, credential, api)
        if key not in listings:
            listings[key] = await _fetch(config, host, credential, read_key, client, api)
            process_vision_store().learn(host, listings[key].models, forget_silent=forget_silent)
        rule = find_rule(config, host, target.config.slug)
        result = match(target, host, listings[key], rule)
        _note_missing(host, target.config.slug, result.status)
        results.append(result)
    await process_vision_store().save()
    return results


def _note_missing(host: str, slug: str | None, status: CardStatus) -> None:
    """Remember a host asked about *slug* that gave no answer (TD-5435)."""
    if status == "fetch_failed":
        process_vision_store().mark_missing(host, slug, "unreachable")
    elif status == "not_listed":
        process_vision_store().mark_missing(host, slug, "unlisted")


async def check_vision(
    config: ModelConfig,
    tier: TierConfig,
    read_key: KeyReader,
    *,
    client: httpx.AsyncClient | None = None,
    forget_silent: bool = False,
) -> str | None:
    """Ask *tier*'s host for its model list, for image support only (TD-5435).

    The same request, key and saved-key rule as a refresh; nothing is
    written to config. Returns the fetch's error, or ``None``. A tier with
    no slug is asked too: its loopback server's list says which model it
    serves. A failed fetch, or a list that does not name the model (for a
    tier with no slug: not exactly one model), is remembered.
    """
    host = resolve_base_url(config, tier).rstrip("/")
    listing = await _fetch(
        config,
        host,
        resolve_credential_id(tier, config),
        read_key,
        client,
        list_api(config, host, tier),
    )
    store = process_vision_store()
    if listing.error is not None:
        store.mark_missing(host, tier.slug, "unreachable")
    else:
        store.learn(host, listing.models, forget_silent=forget_silent)
        named = (
            store.checked(host, tier.slug)
            if tier.slug is not None
            else store.served_model(host) is not None
        )
        if not named:
            store.mark_missing(host, tier.slug, "unlisted")
    await store.save()
    return listing.error


async def _fetch(
    config: ModelConfig,
    host: str,
    credential: str | None,
    read_key: KeyReader,
    client: httpx.AsyncClient | None,
    api: ModelApi,
) -> EndpointModels:
    api_key: str | None = None
    if credential is not None:
        refusal = key_refusal(config, credential, host)
        if refusal is not None:
            return EndpointModels(base_url=host, error=refusal)
        try:
            api_key = await read_key(credential)
        except (KeychainError, NotImplementedError) as e:
            return EndpointModels(base_url=host, error=str(e))
    return await list_endpoint_models(host, api_key, client=client, api=api)
