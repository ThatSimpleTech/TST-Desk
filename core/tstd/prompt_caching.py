"""Prompt caching for models that have it only on request (TD-5526).

Most servers keep a prompt they have read and bill the next one that starts
the same way at a fraction. Claude models do so only when the request says
so, which until now took lines of YAML per model, and with a key from
Anthropic itself was not possible at all: their Chat Completions endpoint
has no caching, only their own API does.

Which hosts, models and API that is stands in ``config.yaml`` under
``prompt_caching``. A model entry turns it off with ``prompt_cache: false``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TypeVar
from urllib.parse import urlsplit

from .config import (
    KeepPromptWarmRule,
    ModelConfig,
    PromptCachingRule,
    TierConfig,
    resolve_base_url,
)
from .model_vision import name_matches
from .wires import ModelApi

_Rule = TypeVar("_Rule", PromptCachingRule, KeepPromptWarmRule)


def first_fitting(rules: Iterable[_Rule], base_url: str, slug: str) -> _Rule | None:
    """The first of *rules* for *slug* at *base_url*."""
    host = urlsplit(base_url).hostname
    for rule in rules:
        if rule.host.strip().casefold() == host and name_matches(slug, rule.models):
            return rule
    return None


def find_rule(config: ModelConfig, base_url: str, slug: str) -> PromptCachingRule | None:
    """The first ``prompt_caching`` rule for *slug* at *base_url*."""
    return first_fitting(config.prompt_caching, base_url, slug)


def rule_for(config: ModelConfig, tier: TierConfig) -> PromptCachingRule | None:
    """The rule *tier*'s requests are cached by, or None when there is nothing to ask for.

    An ``api`` the entry names itself always wins, and the marker is only
    known to the one the rule goes with.
    """
    rule = find_rule(config, resolve_base_url(config, tier), tier.slug or "")
    return rule if rule is not None and tier.api in (None, rule.api or "chat") else None


def caching(config: ModelConfig, tier: TierConfig) -> bool | None:
    """Whether *tier*'s chat steps ask for caching. None: they do not have to."""
    return None if rule_for(config, tier) is None else tier.prompt_cache


def as_asked(config: ModelConfig, tier: TierConfig) -> TierConfig:
    """*tier* with the API it is asked through, when caching decides that.

    A client is built for, and kept under, what this returns.
    """
    rule = rule_for(config, tier) if tier.prompt_cache else None
    if rule is None or rule.api is None or rule.api == tier.api:
        return tier
    return tier.model_copy(update={"api": rule.api})


def list_api(config: ModelConfig, base_url: str, tier: TierConfig | None = None) -> ModelApi:
    """The API whose headers *base_url*'s model list is asked for with (TD-5581)."""
    if tier is not None and tier.api is not None:
        return tier.api
    host = urlsplit(base_url).hostname
    apis = (r.api for r in config.prompt_caching if r.host.strip().casefold() == host)
    return next((api for api in apis if api is not None), "chat")


def cache_prices(rule: PromptCachingRule | None, input_price: float) -> dict[str, float]:
    """What reading and storing cost by *rule*, as the entry's price fields."""
    if rule is None:
        return {}
    shares = {
        "cache_read_price": rule.cache_read_share,
        "cache_write_price": rule.cache_write_share,
    }
    # Rounded: 4.0 * 0.05 and the like would land in the file with a tail.
    return {
        name: round(input_price * share, 6) for name, share in shares.items() if share is not None
    }
