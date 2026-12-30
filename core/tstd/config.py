"""Model configuration schema.

Slugs, prices, and provider URLs live in ``config.yaml`` — never in Python
source code (TD-302). This module loads, validates, and selects presets.

A shipped default config ships with the package; on first load it is copied
to the resolved config path so users can edit it. With no path that is the
user data directory. A daemon passes its data directory, so ``--data-dir``
is the file it reads and writes. Validation produces actionable error
messages that name the offending key.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import re
import shutil
from functools import lru_cache
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from .data_version import newer_writer, tolerated
from .effort import DEFAULT_EFFORT, LEGACY_ULTRACODE, EffortLevel
from .endpoint_gate import ModelConcurrencyConfig
from .hooks_config import HooksConfig
from .logging import get_logger, user_data_dir
from .lsp_config import LspConfig
from .managed_policy import NO_POLICY, SPECIAL_LOCKS, ManagedPolicy, read_policy, set_path
from .mcp_values import coerce_map
from .net import is_loopback_url as is_loopback_url
from .net import is_private_or_loopback_url as is_private_or_loopback_url
from .preset_overrides import PresetOverrides, merged_sections
from .provider import TimeoutConfig
from .shell_read_only import READ_ONLY_ENTRIES
from .wires import ModelApi

TierName = Literal["brain", "worker", "validator"]
TIER_NAMES: tuple[TierName, ...] = ("brain", "worker", "validator")

# Presets shipped with the package (TD-5172): none. A new install adds its
# first model through the "Add a model" walkthrough, so every entry on the
# picker is one the user set up and can name.
PRESETS: tuple[str, ...] = ()

# Empty means "no model set up yet"; the loader falls back to the first
# declared preset when the configured name is missing.
DEFAULT_PRESET = ""

# The picker's built-in sections (TD-5236), in the order it lists them. An
# entry's own ``group`` may be one of these or a name of the person's own.
GROUP_LOCAL = "Local"
GROUP_API = "API"
GROUP_GROK = "Grok"
PICKER_GROUPS: tuple[str, ...] = (GROUP_LOCAL, GROUP_API, GROUP_GROK)

# Implicit keychain account for an unbound remote tier (TD-1717).
DEFAULT_CREDENTIAL_ID = "openrouter"
RESERVED_CREDENTIAL_IDS = frozenset(
    {
        "slack-webhook",
        "ntfy-topic",
        "discord-webhook",
        "telegram-bot",
        "smtp-password",
        "github-oauth",
        "microsoft-oauth",
        "google-oauth",
        "google-client-secret",
    }
)
CREDENTIAL_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")


def _url_hostname(url: str) -> str:
    """A URL's host for a message: never its user name or password."""
    try:
        return urlsplit(url).hostname or "an unnamed host"
    except ValueError:
        return "an unnamed host"


def api_key_name(where: str, value: str) -> str:
    """*value* stripped, when it can name an API key: empty, or a key's slug.

    A feature reads ``tst-<value>`` from the keychain and sends it as a
    bearer token, so the name may not reach another kind of item: a
    reserved account (a webhook, a sign-in token), or one with a dot in
    it (an MCP server's value, a paired computer's key).
    """
    cleaned = value.strip()
    if not cleaned:
        return ""
    if cleaned in RESERVED_CREDENTIAL_IDS:
        raise ValueError(f"{where} names a keychain item that is not an API key")
    if not CREDENTIAL_ID_RE.match(cleaned):
        raise ValueError(f"{where} must be a lowercase slug [a-z][a-z0-9-]{{0,31}}")
    return cleaned


# A second OpenRouter key slugifies to openrouter-2 (TD-1718). Same host.
_OPENROUTER_FAMILY_RE = re.compile(r"^openrouter(?:-\d+)?$")

# Request fields a tier's ``extra_body`` may not set (TD-5008): the loop
# owns them. ``max_completion_tokens`` is the newer OpenAI name for the
# output cap, so it would fight ``max_tokens``.
EXTRA_BODY_RESERVED_KEYS = frozenset(
    {
        "model",
        "messages",
        "tools",
        "tool_choice",
        "stream",
        "stream_options",
        "max_tokens",
        "max_completion_tokens",
    }
)

_DEFAULT_CONFIG_RESOURCE = "config.yaml"


def slugify_credential_name(name: str) -> str:
    """Turn a display name into a keychain-safe credential id."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")[:32]
    if not slug or not slug[0].isalpha():
        slug = ("key-" + slug).strip("-")[:32]
    if not slug or not slug[0].isalpha():
        slug = "key"
    return slug


def allocate_credential_id(name: str, existing: set[str]) -> str:
    """Pick an unused id for *name*, skipping reserved keychain accounts."""
    base = slugify_credential_name(name)
    candidates = [base, *[f"{base}-{n}" for n in range(2, 100)]]
    for candidate in candidates:
        trimmed = candidate[:32]
        if (
            CREDENTIAL_ID_RE.match(trimmed)
            and trimmed not in existing
            and trimmed not in RESERVED_CREDENTIAL_IDS
        ):
            return trimmed
    raise ConfigError(f"Could not allocate a credential id for {name!r}")


def resolve_credential_id(tier: TierConfig, config: ModelConfig | None = None) -> str | None:
    """Keychain account a tier will send, or None when it sends no key.

    A bound id always wins, including on loopback (a local server can
    require ``--api-key``). Unbound loopback stays keyless (TD-1801).
    Unbound remote sends the historical ``openrouter`` key only when its
    ``base_url`` is that key's own host (DOCS2-05): a company gateway written
    without ``credential`` gets no key and keeps its own URL, instead of
    being sent to OpenRouter with the person's OpenRouter key. The host is
    *config*'s ``credentials.openrouter.base_url``, or the shipped one.
    """
    if tier.credential:
        return tier.credential
    if is_loopback_url(tier.base_url):
        return None
    if _same_host(tier.base_url, _default_credential_url(config)):
        return DEFAULT_CREDENTIAL_ID
    return None


def _default_credential_url(config: ModelConfig | None) -> str:
    if config is not None:
        cred = config.credentials.get(DEFAULT_CREDENTIAL_ID)
        if cred is not None and cred.base_url:
            return cred.base_url
    return _shipped_default_credential_url()


@lru_cache(maxsize=1)
def _shipped_default_credential_url() -> str:
    loaded = yaml.safe_load(default_config_yaml())
    creds = loaded.get("credentials") if isinstance(loaded, dict) else None
    entry = creds.get(DEFAULT_CREDENTIAL_ID) if isinstance(creds, dict) else None
    url = entry.get("base_url") if isinstance(entry, dict) else None
    return url if isinstance(url, str) else ""


def _same_host(a: str, b: str) -> bool:
    if not a or not b:
        return False
    left, right = urlsplit(a.strip()), urlsplit(b.strip())
    return (left.scheme, left.hostname, left.port) == (right.scheme, right.hostname, right.port)


def is_openrouter_family(credential_id: str) -> bool:
    """True for ``openrouter`` and ``openrouter-<n>`` (TD-1718)."""
    return _OPENROUTER_FAMILY_RE.fullmatch(credential_id) is not None


def credential_base_url(config: ModelConfig, credential_id: str | None) -> str | None:
    """Host this named key talks to, or None to keep the tier URL.

    A catalog row with ``base_url`` wins. ``openrouter`` / ``openrouter-2``
    without one inherit the shipped OpenRouter host so a second key named
    OPENROUTER still leaves the machine (TD-1718). A keyed local server
    omits ``base_url`` and stays on the tier.
    """
    if not credential_id:
        return None
    cred = config.credentials.get(credential_id)
    if cred is not None and cred.base_url:
        return cred.base_url
    if is_openrouter_family(credential_id):
        default = config.credentials.get(DEFAULT_CREDENTIAL_ID)
        if default is not None and default.base_url:
            return default.base_url
    return None


def resolve_base_url(config: ModelConfig, tier: TierConfig) -> str:
    """Endpoint a turn actually calls (TD-1718).

    Bound (or implicit) credential host first; otherwise the tier URL.
    """
    return credential_base_url(config, resolve_credential_id(tier, config)) or tier.base_url


def apply_credential_host(config: ModelConfig, tier: TierConfig) -> TierConfig:
    """Return *tier* with the credential host applied when it differs."""
    url = resolve_base_url(config, tier)
    if url == tier.base_url:
        return tier
    return tier.model_copy(update={"base_url": url})


class ModelDiscoveryError(Exception):
    """A tier's model could not be resolved from its endpoint (TD-1805).

    Deliberately *not* a :class:`ConfigError`: a config error means the file
    is wrong and editing it is the fix, while this means the file is right
    and the machine is not ready — the same message may succeed once the
    model server is up.  ``endpoint`` and ``fix`` are carried as attributes
    so a caller can render them in its own shape (a doctor row, a wizard
    detail) instead of re-deriving them from the text.
    """

    def __init__(self, message: str, *, endpoint: str, fix: str, server_down: bool = False) -> None:
        super().__init__(f"{message}. {fix}")
        self.endpoint = endpoint
        self.fix = fix
        # Nothing answered yet, or a 5xx: a turn waits for it (server_wait.py).
        self.server_down = server_down


class ReplyGuardConfig(BaseModel):
    """Cut a streamed reply that turned to junk and ask again (TD-5175, reply_guard.py)."""

    model_config = ConfigDict(extra="forbid")

    # Characters from a script nobody in the conversation writes, as a share of recent output.
    junk: bool = True
    junk_ratio: float = Field(default=0.06, gt=0, le=1)
    # One pattern repeated back to back far past any real text.
    repetition: bool = True
    # Tool-call markup (DSML, think tags) in the visible text of a call that offered tools.
    leaked_markup: bool = True
    # Thinking longer than this many characters ends the call; 0 = no cap.
    max_reasoning_chars: int = Field(default=0, ge=0)
    # Withdraw-and-ask-again rounds per model call.
    retries: int = Field(default=2, ge=0, le=5)
    # Merged over the tier's extra_body on a retry after a thinking cap,
    # e.g. ``{chat_template_kwargs: {enable_thinking: false}}``.
    retry_extra_body: dict[str, Any] | None = None


class TierConfig(BaseModel):
    """Configuration for one model tier.

    ``slug`` is optional, and only for a loopback endpoint: a local server's
    model tag belongs to the machine, not to the shipped defaults, so it is
    discovered from ``/v1/models`` on first use (TD-1805).  Omitted and
    ``null`` mean the same thing — a bare ``slug:`` in YAML *is* ``null``, so
    letting them diverge would make whitespace meaningful.  An empty string
    is a validation error rather than a third spelling of "unset": it is a
    half-finished edit, never a statement of intent.
    """

    slug: Annotated[str, Field(min_length=1)] | None = None
    base_url: str = Field(min_length=1)
    input_price: float = Field(ge=0)
    output_price: float = Field(ge=0)
    cache_read_price: float = Field(ge=0)
    # What the provider charges to store prompt tokens in its cache
    # (TD-5280), when that differs from plain input: 1.25 times input on
    # Anthropic models. Unset means "the input price", which is what the
    # meter charged before the field existed.
    cache_write_price: float | None = Field(default=None, ge=0)
    context_window: int = Field(gt=0)
    max_output_tokens: int = Field(gt=0)
    # Whether PNG/JPEG/GIF/WebP attachments are accepted on user turns
    # routed to this tier (TD-4705). true or false always wins. Left out,
    # it follows the model (TD-5435): what its host's model list last said,
    # else whether the name is in ``vision_models``; neither means off.
    # See model_vision.takes_images.
    vision: bool | None = None
    # Which API this model is asked through (TD-5517). None: Chat
    # Completions, until the server refuses it and names another one.
    api: ModelApi | None = None
    # Prompt caching for a model that has it only on request (TD-5526), by
    # the first ``prompt_caching`` rule that fits. Without one this does
    # nothing: most servers cache by themselves.
    prompt_cache: bool = True
    # When true, the picker's effort level goes out as ``reasoning_effort``
    # on this tier's requests. Turn it on only for a gateway or provider
    # that supports the field, so a server that rejects unknown fields
    # never sees it. Default false.
    reasoning_effort: bool = False
    # TD-5458: this model costs nothing (your own server on a public
    # address, a free tier). A remote model with no prices that reports no
    # cost is counted as unpriced, never as $0; this says $0 is the truth.
    # Loopback and private-network hosts are taken as free without it.
    free: bool = False
    # Named key from the credentials catalog (TD-1717). None / omitted /
    # blank means unbound: loopback sends no key, remote uses openrouter.
    credential: str | None = None
    # Provider-specific JSON fields added to every chat request this
    # tier makes (TD-5008), e.g. a llama.cpp server's
    # ``chat_template_kwargs``. They fill in only fields the request left
    # unset. Sent as-is: never put a secret here.
    extra_body: dict[str, Any] | None = None
    # Merged over ``extra_body`` on the worker's one-word verdict calls
    # only (TD-5012): the classifier, DoD polls and worker-backed
    # judgment calls. An 8-token answer ends inside a reasoning model's
    # thinking, so this is where ``enable_thinking: false`` goes without
    # turning it off for the turn or a delegated worker.
    verdict_extra_body: dict[str, Any] | None = None
    # Builtin tools this tier's model sees by name only, behind
    # ``tool_search``, the way MCP tools are deferred (TD-5173). fnmatch
    # patterns, e.g. ``github_*``. A small or heavily quantized model loses
    # the tool-call format once the tool list passes its limit (the 1-bit
    # DeepSeek V4.1 on a local server: about 18k characters of definitions; the full builtin
    # set is about 42k). Empty defers none by pattern; ``tools.core_set``
    # (TD-5483) defers the builtins outside the core set either way.
    deferred_tools: list[str] = Field(default_factory=list)
    # Send the model's plaintext thinking back as ``reasoning_content`` on
    # the tool-call steps it led to (TD-5174). For interleaved-thinking
    # models served by llama.cpp or vLLM (DeepSeek V4.1, Qwen3): without it
    # every step sees an empty think block and plans again from scratch.
    # OpenRouter's ``reasoning_details`` echo (TD-1903) is separate.
    echo_reasoning: bool = False
    # Watch the stream for junk, loops, leaked markup and runaway thinking;
    # cut, withdraw and ask again (TD-5175). None = off.
    reply_guard: ReplyGuardConfig | None = None
    # Provider timeouts in seconds (TD-5106). The defaults are the values
    # every tier used before they were configurable. ``total_timeout``
    # caps one attempt including streaming; ``stream_idle_timeout`` aborts
    # a stream that sends no usable chunk for that long (keep-alive pings
    # do not count). A stall before any output is retried under
    # ``provider_retry``; one partway through a turn's or a helper's reply
    # is dropped and asked once more (TD-5159, TD-5515). null turns either off.
    connect_timeout: float = Field(default=30.0, gt=0)
    read_timeout: float = Field(default=300.0, gt=0)
    total_timeout: float | None = Field(default=None, gt=0)
    stream_idle_timeout: float | None = Field(default=300.0, gt=0)
    # Backup endpoints, tried in order when this tier's own endpoint is
    # down (TD-5120). Each is a whole tier of its own: model, endpoint,
    # key, prices, window and timeouts. Nothing is inherited, so a paid
    # backup can never be priced as the free local model it stands in for.
    fallbacks: list[TierConfig] = Field(default_factory=list)

    def timeout_key(self) -> tuple[float | str | None, ...]:
        """What a provider client carries besides its server and key, as a cache key.

        Its timeouts and, since TD-5517, its ``api``. Two tiers, or a tier
        and its backup (TD-5120), may share one only when these match too.
        """
        return (
            self.connect_timeout,
            self.read_timeout,
            self.total_timeout,
            self.stream_idle_timeout,
            self.api,
        )

    def timeouts(self) -> TimeoutConfig:
        """This tier's timeouts for :class:`~tstd.provider.ProviderClient`."""
        return TimeoutConfig(
            connect=self.connect_timeout,
            read=self.read_timeout,
            total=self.total_timeout,
            stream_idle=self.stream_idle_timeout,
        )

    @field_validator("credential")
    @classmethod
    def _blank_credential_is_unbound(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("extra_body", "verdict_extra_body")
    @classmethod
    def _extra_body_leaves_request_keys_alone(
        cls, value: dict[str, Any] | None, info: ValidationInfo
    ) -> dict[str, Any] | None:
        """Refuse keys the request owns (TD-5008, TD-5012).

        ``extra_body`` only fills in fields a request left unset, so one
        of these would be dropped on some requests and sent on others:
        the model, the transcript, the tools, streaming, or the output
        cap that comes from ``max_output_tokens``. ``verdict_extra_body``
        reaches the request the same way, so the same keys are refused.
        """
        if value is None:
            return None
        clashes = sorted(key for key in value if key in EXTRA_BODY_RESERVED_KEYS)
        if clashes:
            raise ValueError(
                f"{info.field_name} cannot set {', '.join(clashes)}: TST Desk sends "
                f"{'it' if len(clashes) == 1 else 'them'} itself. Use slug for the "
                "model and max_output_tokens for the output cap"
            )
        return value

    @field_validator("extra_body", "verdict_extra_body")
    @classmethod
    def _extra_body_is_plain_json(
        cls, value: dict[str, Any] | None, info: ValidationInfo
    ) -> dict[str, Any] | None:
        """Refuse values the request body cannot carry.

        YAML reads an unquoted ``2026-10-09`` as a date. Left in, it
        loads fine and then fails every request the tier makes, far
        from the line that caused it.
        """
        if value is None:
            return None
        try:
            json.dumps(value, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise ValueError(
                f"{info.field_name} must be plain JSON ({error}). Quote dates, times and "
                "other values YAML would read as something else"
            ) from error
        return value

    @field_validator("fallbacks")
    @classmethod
    def _fallbacks_are_flat_and_named(cls, value: list[TierConfig]) -> list[TierConfig]:
        """A backup names its model and has no backups of its own (TD-5120).

        Discovery asks a server which model it serves, and a backup is
        only asked for when a server is failing, so it must say. One flat,
        ordered list is the whole chain: a nested one would hide an order.
        """
        for index, backup in enumerate(value):
            if backup.fallbacks:
                raise ValueError(
                    f"fallbacks[{index}] cannot list fallbacks of its own; "
                    "put every backup in the tier's list, in the order to try them"
                )
            if backup.slug is None:
                raise ValueError(
                    f"fallbacks[{index}] must name its model (slug); a backup is only "
                    "used when a server is failing, so it is never asked which model it serves"
                )
        return value

    @model_validator(mode="after")
    def _slug_required_off_box(self) -> TierConfig:
        """An off-box tier must name its model (TD-1805).

        Discovery is loopback-only, so a remote tier with no slug can never
        be filled in later — it stays a config error, caught at load rather
        than as a null ``model`` on the wire.
        """
        if self.slug is None and not is_loopback_url(self.base_url):
            # The host only: the whole URL may carry a password (TD-5203).
            raise ValueError(
                f"slug is required for the off-box endpoint at {_url_hostname(self.base_url)}; "
                "only a loopback endpoint discovers its model from /v1/models"
            )
        return self

    def require_slug(self) -> str:
        """The model slug, narrowed to ``str``.

        Unset here means discovery never ran, which is a bug in the call
        path rather than a user's mistake — raising keeps it loud instead of
        sending ``"model": null`` to a provider and reading the reply.
        """
        if self.slug is None:
            raise ModelDiscoveryError(
                f"no model has been resolved for {self.base_url}",
                endpoint=self.base_url,
                fix="Resolve the tier's slug before using it (tstd.discovery).",
            )
        return self.slug

    def verdict_extras(self) -> dict[str, Any] | None:
        """The extras a one-word verdict call sends (TD-5012).

        Every worker verdict path takes its extras from here: the
        classifier, DoD polls and worker-backed judgment calls. With no
        ``verdict_extra_body`` this is ``extra_body`` itself, so the
        request is what TD-5008 sent. Otherwise the two are deep-merged:
        nested maps merge, ``verdict_extra_body`` wins a leaf, and
        neither input is changed.
        """
        if self.verdict_extra_body is None:
            return self.extra_body
        return merge_extra_body(self.extra_body or {}, self.verdict_extra_body)


def merge_extra_body(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge *override* onto *base* into a new dict (TD-5012).

    A key that is a map on both sides merges recursively; anything else
    in *override* replaces what *base* had. The result shares nothing
    mutable with either input.
    """
    merged = copy.deepcopy(base)
    for key, value in override.items():
        existing = merged.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            merged[key] = merge_extra_body(existing, value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


class FastConfig(BaseModel):
    """What the Fast toggle does for this model (TD-5176). Off unless set.

    A local model gets faster by borrowing hardware: ``hook_url`` is a
    loopback switch the daemon calls with ``{"model": hook_model, "on": ...}``
    (e.g. a GPU lender that pauses other services and relaunches the model
    on more cards). An API model gets faster by asking for it:
    ``extra_body`` is merged into every request while Fast is on (e.g. a
    provider's priority tier). Either or both. ``note`` is one line the
    toggle shows, e.g. "Borrows all four GPUs; about 2 min to switch".
    """

    model_config = ConfigDict(extra="forbid")

    hook_url: str | None = None
    hook_model: str | None = Field(default=None, min_length=1, max_length=64)
    extra_body: dict[str, Any] | None = None
    note: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def _does_something(self) -> FastConfig:
        if self.hook_url is None and not self.extra_body:
            raise ValueError("fast needs hook_url, extra_body, or both")
        if self.hook_url is not None and not is_private_or_loopback_url(self.hook_url):
            raise ValueError(
                "fast.hook_url must be a loopback or private LAN/Tailscale URL "
                "(127.0.0.1, ::1, localhost, RFC1918, or Tailscale)"
            )
        return self


class Preset(BaseModel):
    """One entry of the model catalog: a model per role, or the Grok engine.

    A native entry names all three roles. An entry with ``engine: grok``
    runs chats on the Grok CLI, which brings its own model, so it may
    leave the three roles out (TD-5239): all three, or none.
    """

    brain: TierConfig | None = None
    worker: TierConfig | None = None
    validator: TierConfig | None = None
    # JOURNEY1-10: Brain opens every message the person sends, instead of
    # only a chat's first model calls. Off by default: it adds at least one
    # Brain call per message.
    brain_every_message: bool = False
    # Which agent loop a chat on this entry uses (TD-5239). None = the
    # global ``engine.kind``, what every entry meant before.
    engine: Literal["native", "grok"] | None = None
    # How the composer's model picker shows this preset (TD-5172): the name
    # on the list and chip, a one-line ``description`` shown under it, and
    # where it sits: the main list (``primary``), "More models" (``more``),
    # or "Teams" (``team``, tiers on different models). A preset with no
    # label is left off the picker unless it is the active one.
    label: str | None = Field(default=None, min_length=1, max_length=40)
    description: str | None = Field(default=None, max_length=120)
    picker: Literal["primary", "more", "team"] = "primary"
    # The picker's section for this entry (TD-5236). None = the daemon says
    # Grok, Local or API from the entry itself (``ModelConfig.preset_group``).
    group: str | None = Field(default=None, min_length=1, max_length=20)
    # A quick-switch slot, 1 to 9 (TD-5236): ⌘⌥<digit> / Ctrl+Alt+<digit>
    # picks this entry. None = no shortcut. No two entries share one.
    slot: int | None = Field(default=None, ge=1, le=9)
    # The Fast toggle (TD-5176): None = this model has no fast mode.
    fast: FastConfig | None = None
    # Context settings for chats on this model (TD-5234), laid over the
    # global sections of the same names. None = the global values.
    overrides: PresetOverrides | None = None

    @field_validator("description", "group")
    @classmethod
    def _blank_description_is_unset(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @model_validator(mode="after")
    def _roles_and_engine_agree(self) -> Preset:
        named = [name for name in TIER_NAMES if getattr(self, name) is not None]
        if named and len(named) != len(TIER_NAMES):
            missing = ", ".join(name for name in TIER_NAMES if name not in named)
            raise ValueError(f"name all three roles or none of them; missing: {missing}")
        if not named and self.engine != "grok":
            raise ValueError(
                "brain, worker and validator are required. Only an entry with "
                "`engine: grok` may leave them out: the Grok CLI brings its own model"
            )
        if self.engine == "grok":
            # Both act on TST Desk's own loop, which a Grok chat does not run.
            # Refused, not ignored: a setting that does nothing must not sit
            # in the file looking as if it were in force.
            for key in ("overrides", "fast"):
                if getattr(self, key) is not None:
                    raise ValueError(f"`{key}` does nothing on an `engine: grok` entry; remove it")
        return self

    @property
    def has_tiers(self) -> bool:
        """Whether this entry names a model per role (a Grok entry may not)."""
        return self.brain is not None

    def tier_map(self) -> dict[TierName, TierConfig]:
        """The entry's own roles; empty for an entry with none."""
        found: dict[TierName, TierConfig] = {}
        for name in TIER_NAMES:
            tier: TierConfig | None = getattr(self, name)
            if tier is not None:
                found[name] = tier
        return found


class CredentialConfig(BaseModel):
    """Display name and optional host for one keychain-backed API key.

    The secret is never here. The mapping key is the id. ``name`` is what
    Settings shows. ``base_url`` is the host this key talks to (TD-1718):
    a bound tier uses it instead of the preset URL, so picking OpenRouter
    on a local preset does not send an OpenRouter slug to localhost.
    Omit it for a keyed local server — the tier URL stays in charge.
    """

    name: str = Field(min_length=1, max_length=40)
    base_url: str | None = None

    @field_validator("base_url")
    @classmethod
    def _blank_base_url_is_unset(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().rstrip("/")
        return cleaned or None

    @model_validator(mode="after")
    def _base_url_is_http(self) -> CredentialConfig:
        if self.base_url is None:
            return self
        try:
            parts = urlsplit(self.base_url)
        except ValueError as e:
            raise ValueError("credential base_url is not a URL") from e
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ValueError("credential base_url must be an http(s) OpenAI-compatible endpoint")
        return self


@lru_cache(maxsize=1)
def _shipped_search_fallbacks() -> tuple[str, ...]:
    """Fallback search endpoints from the shipped config, not from source.

    The fallback URLs live in the shipped ``config.yaml`` (prime directive
    §2.7: destinations come from configuration, never from a literal — the
    outbound-hosts test enforces it). Reading them here, as the field's
    default, heals existing user copies too: the loader only fills missing
    top-level sections, so a user ``search:`` section from before this key
    existed would otherwise pin an empty list forever. An explicit empty
    list still disables fallback.
    """
    try:
        data = yaml.safe_load(default_config_yaml())
    except (OSError, yaml.YAMLError):
        return ()
    if not isinstance(data, dict):
        return ()
    search = data.get("search")
    if not isinstance(search, dict):
        return ()
    urls = search.get("fallback_base_urls")
    if not isinstance(urls, list):
        return ()
    return tuple(u.strip() for u in urls if isinstance(u, str) and u.strip())


class SearchConfig(BaseModel):
    """Web search and page fetch (TD-609, TD-610).

    ``base_url`` is the first host ``web_search`` tries; each entry of
    ``fallback_base_urls`` is tried in order when the ones before it fail
    or return nothing parseable. ``web_fetch`` takes a URL the user
    approved. Empty ``base_url`` disables the primary only — fallbacks
    still run; all empty disables search. ``fetch_page_chars`` and
    ``fetch_cache_seconds`` size ``web_fetch``'s windows and its
    in-memory page cache (TD-5114).
    """

    base_url: str = ""
    fallback_base_urls: list[str] = Field(
        default_factory=lambda: list(_shipped_search_fallbacks()),
        description="Search endpoints tried in order after base_url fails",
    )
    timeout_seconds: float = Field(default=15.0, gt=0)
    max_results: int = Field(default=8, ge=1, le=20)
    fetch_max_bytes: int = Field(default=200_000, ge=1)
    # TD-5114: a page is read in windows of this many characters, and kept
    # in memory this long so the next window or question skips the download.
    fetch_page_chars: int = Field(default=30_000, ge=1_000)
    fetch_cache_seconds: int = Field(default=900, ge=0, le=86_400)


class LocalServerConfig(BaseModel):
    """A model server "Find models on this computer" asks (TD-5180).

    Loopback only: the button must never reach past this machine, so an
    off-box ``base_url`` fails the config load instead of being skipped.
    """

    name: str = Field(min_length=1, max_length=40)
    base_url: str = Field(min_length=1)

    @field_validator("base_url")
    @classmethod
    def _loopback_only(cls, value: str) -> str:
        url = value.strip().rstrip("/")
        if not url.startswith(("http://", "https://")) or not is_private_or_loopback_url(url):
            raise ValueError(
                "local_servers base_url must be a loopback or private LAN/Tailscale http(s) URL"
            )
        return url


class PromptCachingRule(BaseModel):
    """Models on one host that keep a prompt only when asked to (TD-5526)."""

    model_config = ConfigDict(extra="forbid")

    host: str = Field(min_length=1)
    # Patterns as in ``vision_models``.
    models: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1)
    # The API the marker belongs to, when it is not Chat Completions. A
    # model this rule fits is asked through it.
    api: ModelApi | None = None
    # What reading and storing cost as a share of the input price, for a
    # host whose model list has no prices for them.
    cache_read_share: float | None = Field(default=None, ge=0)
    cache_write_share: float | None = Field(default=None, ge=0)


class KeepPromptWarmRule(BaseModel):
    """Models on one host whose prompt is kept warm while a turn waits (TD-5596)."""

    model_config = ConfigDict(extra="forbid")

    host: str = Field(min_length=1)
    # Patterns as in ``vision_models``.
    models: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1)
    # From one small call to the next. Shorter than what the provider remembers for.
    seconds: float = Field(default=240, gt=0, allow_inf_nan=False)


class ProjectContextConfig(BaseModel):
    """Pinned-file budget on the brain prompt (TD-2805)."""

    token_budget: int = Field(default=2000, ge=1)


class SteeringConfig(BaseModel):
    """Which extra steering files discovery may read (TD-4845).

    ``claude_global_fallback`` gates ``~/.claude/CLAUDE.md`` and, since
    TD-5011, ``~/.claude/skills/``.  Workspace and nested ``CLAUDE.md``
    files and a workspace's own ``.claude/skills/`` are project files and
    stay on. Default false: TST Desk's global file is
    ``~/.tstdesk/AGENTS.md``, and Claude Code's rules and skill catalog
    are not spent in the prompt or followed into an outside import.
    """

    claude_global_fallback: bool = False


DEFAULT_LOG_MAX_EVENTS = 10000

# 15 minutes. A research turn makes many tool calls; 120 seconds recorded
# it as a timeout, and the retry table then tried the same job again.
DEFAULT_MAX_RUN_SECONDS = 900


class ProviderRetryConfig(BaseModel):
    """How long to keep trying a retryable provider failure (429, 5xx).

    The shipped default, 5 retries, spends six attempts in about half a
    minute. 3 spends four attempts inside roughly eight seconds, which
    covers a blip and nothing longer. A gateway serving a shared
    upstream pool answers "temporarily rate-limited upstream, please retry
    shortly" and sends no ``Retry-After``, so eight seconds of patience ends
    the turn while the capacity it needed was still a minute out. The cost of
    raising this is turn latency on a provider that is genuinely down; the
    cost of leaving it low is a turn that fails for want of waiting.

    ``max_delay`` caps a single wait; ``max_retries`` caps how many there
    are. Attempts back off exponentially from ``initial_delay``, so 8 retries
    is roughly three minutes of persistence, not eight seconds.
    """

    max_retries: int = Field(default=5, ge=0, le=20)
    initial_delay: float = Field(default=1.0, gt=0)
    max_delay: float = Field(default=60.0, gt=0)


class SchedulerConfig(BaseModel):
    """How long one turn may run before it is stopped (TD-3819).

    Scheduled runs and ``tst run`` both start from this. A job may name
    its own limit, from 1 to 60 minutes. ``tst run --timeout`` replaces
    this base for one command and still adds the provider retry allowance.
    Above an hour is refused: an unattended slot that needs longer is the
    wrong shape, and the receipt is in minutes of this budget.
    """

    max_run_seconds: float = Field(default=DEFAULT_MAX_RUN_SECONDS, gt=0, le=8 * 60 * 60)


class WorktreeConfig(BaseModel):
    """A git worktree per session (TD-5126), machine-wide.

    ``enabled`` defaults to False so sessions work directly in the checkout
    unless the user opts into per-session git worktrees. ``folder`` holds
    the worktrees; empty is ``worktrees/`` in the data dir, outside every
    repository. ``setup_timeout_s`` bounds a workspace's ``worktree.setup``.
    """

    enabled: bool = False
    folder: str = ""
    setup_timeout_s: int = Field(default=600, ge=10, le=3600)

    @field_validator("folder")
    @classmethod
    def _absolute(cls, value: str) -> str:
        """A relative folder meant one place to Python and another to git (TD-5161)."""
        if value.strip() and not Path(value.strip()).expanduser().is_absolute():
            raise ValueError(
                f"worktree.folder must be an absolute path (or start with ~), not {value!r}"
            )
        return value


class CodeFeedConfig(BaseModel):
    """Where the Code section reads its feed (TD-5440), machine-wide.

    ``folder`` holds ``cards/*.json`` and ``events.jsonl``, written by any
    tool; empty is ``code-feed/`` in the data dir. TST Desk only reads it.
    """

    folder: str = ""

    @field_validator("folder")
    @classmethod
    def _absolute(cls, value: str) -> str:
        if value.strip() and not Path(value.strip()).expanduser().is_absolute():
            raise ValueError(
                f"code_feed.folder must be an absolute path (or start with ~), not {value!r}"
            )
        return value


class SessionConfig(BaseModel):
    """On-disk session event-log window (TD-2901).

    Count of events, not bytes: attach is ``from_seq``, and a byte cap
    would drop a different prefix than the seq cursor. Zero and omitted
    must not mean unbounded — the default is ``DEFAULT_LOG_MAX_EVENTS``.
    Past the cap the oldest tenth goes at once (TD-5193), so the window
    holds 90-100% of it and a long streamed reply is not a rewrite per event.

    ``send_file_max_bytes`` and ``send_file_session_max_bytes`` cap the
    copies ``send_file`` keeps (TD-5143): per file, and per session in all.
    The 2 GiB per-file ceiling matches both receivers' caps.
    """

    log_max_events: int = Field(default=DEFAULT_LOG_MAX_EVENTS, ge=1)
    send_file_max_bytes: int = Field(default=536_870_912, ge=1, le=2_147_483_648)
    send_file_session_max_bytes: int = Field(default=4_294_967_296, ge=1)
    # What ``show_artifact`` may put in the Artifacts pane (TD-5254): the
    # most text one artifact holds, and how many a session keeps. Two MiB
    # is the most the window's preview reads, so anything shown opens.
    artifact_max_bytes: int = Field(default=2_097_152, ge=1, le=2_097_152)
    artifact_max_count: int = Field(default=200, ge=1, le=10_000)
    # Reasoning effort a session starts with until the picker sets one.
    default_effort: EffortLevel = DEFAULT_EFFORT
    # Whether a new session starts with Ultracode on (TD-5195).
    default_ultracode: bool = False

    @model_validator(mode="before")
    @classmethod
    def _legacy_ultracode(cls, data: Any) -> Any:
        # Ultracode was a sixth effort level before TD-5195. An old config's
        # ``default_effort: ultracode`` still loads, as Max with the switch on.
        if isinstance(data, dict) and data.get("default_effort") == LEGACY_ULTRACODE:
            data = {**data, "default_effort": "max"}
            if data.get("default_ultracode") is None:
                data["default_ultracode"] = True
        return data


class ModelRefreshConfig(BaseModel):
    """Refresh every model's card in the background (TD-5197).

    A little after the daemon starts, and then every ``every_hours``, each
    preset's tiers are refreshed from their hosts' model lists the way
    Settings' Refresh does: prices, windows and the host's spelling of the
    slug. Off the chat path; a host that is down leaves config as it was.
    ``auto: false`` leaves refreshing to Settings.
    """

    model_config = ConfigDict(extra="forbid")

    auto: bool = True
    every_hours: float = Field(default=24.0, ge=1.0, le=720.0)


class WorkflowConfig(BaseModel):
    """Limits for the ``workflow`` tool, which runs workers side by side (TD-5195).

    ``max_parallel`` is how many workers run at once; size it to what the
    worker model's server can serve together. ``max_tasks`` is how many
    tasks one call may hold; the rest wait for a free slot.
    """

    model_config = ConfigDict(extra="forbid")

    max_parallel: int = Field(default=6, ge=1, le=16)
    max_tasks: int = Field(default=16, ge=1, le=64)


class ClearToolResultsConfig(BaseModel):
    """Clear stale tool results before whole turns compact (TD-5115).

    Once the prompt is over the compaction budget, the tool results of
    earlier turns become, in one batch, a one-line placeholder naming the
    tool, its target and the size that went. The newest
    ``keep_recent_tool_results`` results and every result of a tool in
    ``exclude_tools`` stay, and so does every ``ask_user`` answer
    (``context_clear.ALWAYS_KEPT_TOOLS``, TD-5121). A clear that cannot free
    ``clear_at_least_tokens`` does not happen: rewriting an old result
    costs a local server its cached prefix, so it has to buy room
    (see :mod:`tstd.context_clear`).
    """

    enabled: bool = True
    keep_recent_tool_results: int = Field(default=3, ge=0)
    clear_at_least_tokens: int = Field(default=2_000, ge=0)
    exclude_tools: list[str] = Field(default_factory=list)

    @field_validator("exclude_tools", mode="before")
    @classmethod
    def _clean_tool_names(cls, value: object) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("exclude_tools must be a list of tool names")
        names: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("exclude_tools must be a list of tool names")
            name = item.strip()
            if name and name not in names:
                names.append(name)
        return names


class CompactionConfig(BaseModel):
    """How compaction writes its summary and what it keeps (TD-5128).

    ``summary: model`` asks the worker tier for a structured summary
    (goal, decisions, files touched, open items) with ``summary_prompt``,
    or the built-in prompt when that is empty.  A worker that fails, times
    out or answers without the built-in prompt's four headings leaves the
    extractive summary in its place.  ``extractive`` never calls a model.

    Once the prompt passes ``background_percent`` of the compaction budget,
    the summary of the turns that would go is written in the background,
    so the turn that reaches the budget does not wait for it; 0 turns that
    off.  After a compaction, the files read or changed in the turns that
    went are read again from disk, newest first, up to ``reinject_files``
    files and ``reinject_tokens`` tokens.

    Compaction never cuts inside the running turn. Once that turn's prompt
    passes ``fold_at_tokens`` (or half the compaction budget, when lower),
    its older steps fold into one note with the task list, and the latest
    steps stay word for word (TD-5460, :mod:`tstd.turn_fold`); 0 turns
    that off.
    """

    model_config = ConfigDict(extra="forbid")

    summary: Literal["model", "extractive"] = "model"
    summary_prompt: str = ""
    summary_max_tokens: int = Field(default=4_096, ge=64)
    summary_timeout_seconds: float = Field(default=120.0, gt=0)
    background_percent: int = Field(default=75, ge=0, le=99)
    reinject_files: int = Field(default=5, ge=0)
    reinject_tokens: int = Field(default=6_000, ge=0)
    fold_at_tokens: int = Field(default=200_000, ge=0)


# How many model calls one delegated child may make unless config says more
# (TD-5265). The number TD-4602 shipped with, and still the default.
DEFAULT_CHILD_MAX_ITERATIONS = 24


class DelegateBackgroundConfig(BaseModel):
    """Limits for a ``delegate`` child started with ``background: true`` (TD-5299).

    A background worker belongs to its turn: the turn waits for it. Each
    worker has its own call, time and spend ceiling, and always honours
    the session's caps, skip-all or not. ``max_running`` is how many run at
    once in one session; more wait their turn in a queue.
    """

    model_config = ConfigDict(extra="forbid")

    max_running: int = Field(default=4, ge=1, le=16)
    max_per_turn: int = Field(default=8, ge=1, le=32)
    max_iterations: int = Field(default=24, ge=1, le=200)
    max_minutes: int = Field(default=30, ge=1, le=240)
    max_usd: float = Field(default=5.0, gt=0)


class DelegateConfig(BaseModel):
    """Limits for a ``delegate`` child (TD-5265).

    ``max_iterations`` is how many model calls one child may make before it
    stops with what it has. Eight suits a lookup; a child that edits several
    files and runs a test needs more. The session's own ``caps`` still
    bound the total: a child's calls count against the same iteration,
    spend and time caps as its parent's.
    """

    model_config = ConfigDict(extra="forbid")

    max_iterations: int = Field(default=DEFAULT_CHILD_MAX_ITERATIONS, ge=1, le=200)
    background: DelegateBackgroundConfig = Field(default_factory=DelegateBackgroundConfig)


def _default_consult_tiers() -> list[TierName]:
    return ["worker"]


class ConsultConfig(BaseModel):
    """The ``consult`` tool (TD-5119): the acting tier asks a stronger one.

    ``tiers`` names the tiers offered the tool; any tier not listed is off.
    The default lists only the worker, so worker turns and delegate
    children (which run on the worker tier) have it and the brain and the
    validator do not. ``max_per_turn`` caps the consults of one user turn,
    a delegate child's included.
    """

    tiers: list[TierName] = Field(default_factory=_default_consult_tiers)
    max_per_turn: int = Field(default=2, ge=1, le=20)

    @field_validator("tiers")
    @classmethod
    def _dedupe_tiers(cls, value: list[TierName]) -> list[TierName]:
        return list(dict.fromkeys(value))

    def allows(self, tier: str | None) -> bool:
        """Whether *tier* is offered ``consult``."""
        return tier in self.tiers


class ShellReadOnlyConfig(BaseModel):
    """The read-only shell list (TD-5103): commands that run without asking.

    Starts from ``READ_ONLY_ENTRIES``; config may trim or extend the list
    with additional commands (single program names like ``env`` or
    ``program subcommand`` pairs like ``git rev-parse``) or disable it
    entirely with ``enabled: false``.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    commands: list[str] = Field(default_factory=lambda: list(READ_ONLY_ENTRIES))

    @field_validator("commands")
    @classmethod
    def _validate_commands(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in value:
            cmd = " ".join(raw.split())
            if not cmd:
                raise ValueError("shell.read_only.commands entries must be non-empty")
            if any(ch in cmd for ch in ";|&$`><\n\r\0"):
                raise ValueError(
                    f"shell.read_only.commands entry {raw!r} contains shell metacharacters"
                )
            parts = cmd.split(" ")
            if len(parts) > 2:
                raise ValueError(
                    f"shell.read_only.commands entry {raw!r} must be a program "
                    "or 'program subcommand'"
                )
            cleaned.append(cmd)
        return list(dict.fromkeys(cleaned))

    def entries(self) -> frozenset[str]:
        """The entries in force: none when the list is off."""
        return frozenset(self.commands) if self.enabled else frozenset()


class ShellConfig(BaseModel):
    """The shell tool's user-level settings (TD-5103).

    Unknown keys are refused (TD-5160): ``readonly:`` for ``read_only:``
    would otherwise keep the whole list on without a word.
    ``sanitize_env`` defaults to ``False`` so user developer credentials
    (``AWS_*``, ``GITHUB_TOKEN``, ``DATABASE_URL``, etc.) remain available
    in interactive shell commands unless explicitly stripped.
    """

    model_config = ConfigDict(extra="forbid")

    read_only: ShellReadOnlyConfig = Field(default_factory=ShellReadOnlyConfig)
    sanitize_env: bool = False


class SandboxDefaults(BaseModel):
    """The shell sandbox's user-level settings (TD-5295).

    A workspace's own ``sandbox:`` section may tighten these. Turning the
    sandbox off, excluding a command or turning on auto-run there is a
    loosening that waits for the trust card. ``on_partial`` and ``default``
    are not accepted in a workspace file at all.
    """

    model_config = ConfigDict(extra="forbid")

    # off: only a workspace that says ``enabled: true`` is sandboxed.
    # on: every interactive shell command is, unless the workspace says otherwise
    # (trusted). require: the same, and a partial sandbox refuses instead of asking.
    default: Literal["off", "on", "require"] = "off"
    # A sandboxed command where the sandbox is only partial: ask, naming the gaps,
    # or refuse.
    on_partial: Literal["ask", "refuse"] = "ask"
    # TD-5306: deny (no network at all) or allowlist (the hosts on a
    # workspace's ``boundary.network``, through the sandbox's egress proxy).
    network: Literal["deny", "allowlist"] = "deny"
    auto_allow: bool = False
    hidden_paths: list[str] = Field(default_factory=list, max_length=100)
    # TD-5399: closed by a newer version's unknown sandbox setting; a
    # workspace cannot loosen it then (shell_sandbox.effective).
    _locked: bool = PrivateAttr(default=False)

    @property
    def locked(self) -> bool:
        return self._locked

    @field_validator("default", mode="before")
    @classmethod
    def _yaml_off(cls, v: Any) -> Any:
        # YAML reads a bare ``off`` / ``on`` as a boolean.
        if v is False:
            return "off"
        if v is True:
            return "on"
        return v

    @field_validator("hidden_paths")
    @classmethod
    def _non_empty(cls, v: list[str]) -> list[str]:
        if any(not item.strip() for item in v):
            raise ValueError("entries must be non-empty strings")
        return [item.strip() for item in v]


class EmbeddingsConfig(BaseModel):
    """Local embeddings sidecar (TD-2202, TD-2204).

    ``base_url`` is the only host the embeddings client may reach. Empty
    disables. The client speaks OpenAI ``POST /v1/embeddings``, never
    Ollama's native embed route.

    ``command`` is host-only. Empty or omitted means attach-only: the
    client POSTs to ``base_url`` if something is already listening. A
    filled ``base_url`` never causes a spawn.
    """

    #: ENT2-03: off unless the person turns it on. Each turn sends the message
    #: and every memory note to ``base_url``, so a filled URL alone (every
    #: install's copied config.yaml has one) sends nothing.
    enabled: bool = False
    base_url: str = ""
    model: str = ""
    timeout_seconds: float = Field(default=2.0, gt=0)
    top_k: int = Field(default=4, ge=1)
    token_budget: int = Field(default=2000, ge=1)
    command: str | list[str] = ""

    @field_validator("command", mode="before")
    @classmethod
    def _coerce_command(cls, value: Any) -> str | list[str]:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return [str(item) for item in value]
        raise ValueError("command must be a string or a list of arguments")


class SlackNotifyConfig(BaseModel):
    """Slack incoming webhook (TD-3801). Off by default.

    ``host`` is the only host ``tstd.notify.slack.send`` may reach. The
    webhook URL itself is a keychain secret (account ``tst-slack-webhook``),
    never this file, never a log, never the audit database. Empty ``host``
    or ``enabled: false`` means no send.
    """

    enabled: bool = False
    host: str = ""
    timeout_seconds: float = Field(default=5.0, gt=0)


class NtfyNotifyConfig(BaseModel):
    """ntfy topic POST (TD-3802). Off by default.

    ``host`` is the only host ``tstd.notify.ntfy.send`` may reach. The
    topic URL itself is a keychain secret (account ``tst-ntfy-topic``),
    never this file, never a log, never the audit database. Empty ``host``
    or ``enabled: false`` means no send.
    """

    enabled: bool = False
    host: str = ""
    timeout_seconds: float = Field(default=5.0, gt=0)


class DiscordNotifyConfig(BaseModel):
    """Discord incoming webhook (TD-4707). Off by default.

    ``host`` is the only host ``tstd.notify.discord.send`` may reach. The
    webhook URL itself is a keychain secret (account ``tst-discord-webhook``),
    never this file, never a log, never the audit database. Empty ``host``
    or ``enabled: false`` means no send.
    """

    enabled: bool = False
    host: str = ""
    timeout_seconds: float = Field(default=5.0, gt=0)


class TelegramNotifyConfig(BaseModel):
    """Telegram Bot API sendMessage (TD-4707). Off by default.

    ``host`` is the only host ``tstd.notify.telegram.send`` may reach. The
    bot URL itself is a keychain secret (account ``tst-telegram-bot``),
    including ``chat_id`` as a query parameter. Never this file, never a
    log, never the audit database. Empty ``host`` or ``enabled: false``
    means no send.
    """

    enabled: bool = False
    host: str = ""
    timeout_seconds: float = Field(default=5.0, gt=0)


_config_log = get_logger("tstd.config")


class EmailNotifyConfig(BaseModel):
    """SMTP report delivery (TD-3820). Off by default.

    ``host`` is the only host ``tstd.notify.email.send`` may reach. The
    password is a keychain secret (account ``tst-smtp-password``), never
    this file. A ``password`` key in yaml is dropped and never stored.
    """

    enabled: bool = False
    # smtp keeps TD-3820. microsoft sends through Graph (TD-4853).
    # google sends through Gmail after Settings signs in (TD-4854).
    method: Literal["smtp", "microsoft", "google"] = "smtp"
    host: str = ""
    port: int = Field(default=587, ge=1, le=65535)
    security: Literal["starttls", "tls"] = "starttls"
    username: str = ""
    from_address: str = ""
    timeout_seconds: float = Field(default=30.0, gt=0)

    @model_validator(mode="before")
    @classmethod
    def _drop_password(cls, data: object) -> object:
        if isinstance(data, dict) and "password" in data:
            # The value must not appear in the warning or in a later
            # validation error that echoes the input.
            _config_log.warning(
                "notify.email.password ignored; the SMTP password lives in the keychain"
            )
            return {key: value for key, value in data.items() if key != "password"}
        return data

    @field_validator("host", "username", "from_address")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        return value.strip()


def _bare_host(value: str, label: str) -> str:
    """Bare hostname from config. Empty stays empty so the connector stays off."""
    cleaned = value.strip().lower()
    if not cleaned:
        return ""
    if "://" in cleaned or "/" in cleaned or "@" in cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError(f"{label} must be a bare hostname")
    return cleaned


def _github_host(value: str) -> str:
    return _bare_host(value, "connectors.github host")


# common / organizations / consumers, a tenant GUID, or a domain. No slash:
# the value is one path segment on the login host.
_MICROSOFT_TENANT = re.compile(
    r"^(?:common|organizations|consumers|"
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*)$"
)


class GithubConnectorConfig(BaseModel):
    """GitHub App device flow. Off until a client id and both hosts are set.

    Host defaults are empty here. The shipped ``config.yaml`` names the
    public hosts. Tokens are not fields of this model (TD-4852).
    """

    model_config = ConfigDict(extra="forbid")

    client_id: str = ""
    api_host: str = ""
    web_host: str = ""
    timeout_seconds: float = Field(default=20.0, gt=0)

    @field_validator("client_id")
    @classmethod
    def _strip_client_id(cls, value: str) -> str:
        return value.strip()

    @field_validator("api_host", "web_host")
    @classmethod
    def _host(cls, value: str) -> str:
        return _github_host(value)

    def enabled(self) -> bool:
        """False when the user has not named an App or a host."""
        return bool(self.client_id and self.api_host and self.web_host)


class MicrosoftConnectorConfig(BaseModel):
    """Microsoft identity platform, public client, auth code + PKCE (TD-4853).

    Off until a client id and both hosts are set. ``tenant`` defaults to
    ``common``. Host defaults are empty here. The shipped ``config.yaml``
    names the public hosts. Tokens are not fields of this model.
    """

    model_config = ConfigDict(extra="forbid")

    client_id: str = ""
    tenant: str = "common"
    login_host: str = ""
    graph_host: str = ""
    timeout_seconds: float = Field(default=20.0, gt=0)
    sign_in_timeout_seconds: float = Field(default=300.0, gt=0)

    @field_validator("client_id")
    @classmethod
    def _strip_client_id(cls, value: str) -> str:
        return value.strip()

    @field_validator("tenant")
    @classmethod
    def _tenant(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            return "common"
        if not _MICROSOFT_TENANT.fullmatch(cleaned):
            raise ValueError("connectors.microsoft.tenant is not a tenant id or alias")
        return cleaned

    @field_validator("login_host", "graph_host")
    @classmethod
    def _host(cls, value: str) -> str:
        return _bare_host(value, "connectors.microsoft host")

    def enabled(self) -> bool:
        """False when the user has not named an app registration or a host."""
        return bool(self.client_id and self.login_host and self.graph_host and self.tenant)


class GoogleConnectorConfig(BaseModel):
    """Google installed-app sign-in for Gmail send (TD-4854).

    Off until a client id and every host are set. The desktop client
    secret is not a field: Google does not treat it as confidential, and
    it still lives in the keychain. A ``client_secret`` key in yaml is
    dropped. Host defaults are empty here. The shipped ``config.yaml``
    names the public hosts.
    """

    model_config = ConfigDict(extra="forbid")

    client_id: str = ""
    auth_host: str = ""
    token_host: str = ""
    userinfo_host: str = ""
    gmail_host: str = ""
    timeout_seconds: float = Field(default=20.0, gt=0)
    sign_in_timeout_seconds: float = Field(default=300.0, gt=0)

    @model_validator(mode="before")
    @classmethod
    def _drop_client_secret(cls, data: object) -> object:
        if isinstance(data, dict) and "client_secret" in data:
            _config_log.warning(
                "connectors.google.client_secret ignored; the client secret lives in the keychain"
            )
            return {key: value for key, value in data.items() if key != "client_secret"}
        return data

    @field_validator("client_id")
    @classmethod
    def _strip_client_id(cls, value: str) -> str:
        return value.strip()

    @field_validator("auth_host", "token_host", "userinfo_host", "gmail_host")
    @classmethod
    def _host(cls, value: str) -> str:
        return _bare_host(value, "connectors.google host")

    def enabled(self) -> bool:
        """False when the user has not named a client id or a host."""
        return bool(
            self.client_id
            and self.auth_host
            and self.token_host
            and self.userinfo_host
            and self.gmail_host
        )


class ConnectorsConfig(BaseModel):
    """Outbound account connectors. Each one is off until configured."""

    model_config = ConfigDict(extra="forbid")

    github: GithubConnectorConfig = Field(default_factory=GithubConnectorConfig)
    microsoft: MicrosoftConnectorConfig = Field(default_factory=MicrosoftConnectorConfig)
    google: GoogleConnectorConfig = Field(default_factory=GoogleConnectorConfig)


class NotifyConfig(BaseModel):
    """Outbound notification channels. Slack is the default; no gateway."""

    slack: SlackNotifyConfig = Field(default_factory=SlackNotifyConfig)
    ntfy: NtfyNotifyConfig = Field(default_factory=NtfyNotifyConfig)
    discord: DiscordNotifyConfig = Field(default_factory=DiscordNotifyConfig)
    telegram: TelegramNotifyConfig = Field(default_factory=TelegramNotifyConfig)
    email: EmailNotifyConfig = Field(default_factory=EmailNotifyConfig)


class SpeechConfig(BaseModel):
    """Hold-to-talk transcription (TD-4701). Off by default.

    ``base_url`` is the OpenAI-compatible transcriptions root (include
    ``/v1``). Empty means unconfigured. There is no shipped cloud URL.
    Optional ``credential`` names a keychain id; the secret is never this
    file, never a log, never the audit database.
    """

    enabled: bool = False
    base_url: str = ""
    model: str = ""
    timeout_seconds: float = Field(default=30.0, gt=0)
    credential: str = ""

    @field_validator("base_url")
    @classmethod
    def _strip_base_url(cls, value: str) -> str:
        return value.strip().rstrip("/")

    @field_validator("model")
    @classmethod
    def _strip_model(cls, value: str) -> str:
        return value.strip()

    @field_validator("credential")
    @classmethod
    def _valid_credential(cls, value: str) -> str:
        return api_key_name("speech.credential", value)

    @model_validator(mode="after")
    def _base_url_is_http_when_set(self) -> SpeechConfig:
        if not self.base_url:
            return self
        try:
            parts = urlsplit(self.base_url)
        except ValueError as e:
            raise ValueError("speech.base_url is not a URL") from e
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ValueError("speech.base_url must be an http(s) OpenAI-compatible endpoint")
        return self


class GroundingConfig(BaseModel):
    """Local click-grounding model (TD-3902).

    Empty ``base_url`` is off: desktop clicks use the intended (x, y)
    (TD-3304). A filled URL must be loopback — off-box is a load error,
    not a silent remote call. Optional ``slug`` is discovered from
    ``/v1/models`` the same way a loopback tier is (TD-1805).
    """

    base_url: str = ""
    slug: Annotated[str, Field(min_length=1)] | None = None
    timeout_seconds: float = Field(default=8.0, gt=0)

    @field_validator("base_url")
    @classmethod
    def _strip_base_url(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _loopback_only(self) -> GroundingConfig:
        if self.base_url and not is_private_or_loopback_url(self.base_url):
            raise ValueError(
                "computer_use.grounding.base_url must be a loopback or private LAN/Tailscale "
                "endpoint; public internet grounding is not allowed"
            )
        return self


class AccessibilityConfig(BaseModel):
    """Accessibility-tree desktop tools on the ``agent-desktop`` CLI (TD-5220).

    Off by default. ``binary`` empty looks beside the packaged daemon, then
    on ``PATH``. Whatever runs must match ``sha256`` or, when that is
    empty, a digest in the built-in pin table, or the tools refuse.
    """

    enabled: bool = False
    binary: str = ""
    sha256: str = ""
    timeout_seconds: float = Field(default=20.0, gt=0)
    max_snapshot_chars: int = Field(default=12000, ge=1000)

    @field_validator("binary", "sha256")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()

    @field_validator("sha256")
    @classmethod
    def _hex_digest(cls, value: str) -> str:
        if value and not re.fullmatch(r"[0-9a-fA-F]{64}", value):
            raise ValueError("computer_use.accessibility.sha256 must be 64 hex characters")
        return value.lower()


class ComputerUseConfig(BaseModel):
    """Desktop computer-use sidecar (TD-3301) and browser (TD-1710).

    Empty ``command`` is mock-only: no child, no real pointer. A non-empty
    value is argv for ``mcp/tst-cu-mcp`` over stdio. The daemon owns the
    child. No socket.

    ``browser`` is ``panel`` (default, TD-5471): on macOS TST Desk's own
    browser in the side panel, reached over the window host's socket, with the
    person's Chrome beside it for pages from the disk and ``browser_check``;
    on Linux and Windows that Chrome alone (TD-5591). ``playwright``
    is a headless Chromium when installed, with its profile under the user
    data dir, not the workspace; missing, it falls back to the mock.
    ``mock`` is for tests and is never offered to a model.

    ``browser_program`` is the Chrome, Chromium, Edge or Brave the agent
    uses, as a full path. Empty: the usual places are looked through. In the
    file only (TD-5591).

    ``browser_asks`` puts the approval card back on browser actions. Off
    by default: acting in the agent's browser runs without asking.

    ``grounding`` is an optional local vision model for click targeting
    (TD-3902). Empty ``grounding.base_url`` leaves the TD-3304 path.

    ``local_worker_preset`` names the preset whose *worker* tier is used
    for the worker client after a session has used a desktop_ or
    browser_ tool (TD-3903). Default empty: never remap (TD-5172).
    Brain stays on the active preset.

    ``accessibility`` turns on the element-level desktop tools (TD-5220).

    ``stop_shortcut`` is the system-wide combo that stops computer use on
    the whole machine, even with TST Desk in the background (TD-5224). It
    only engages; resume is a click in TST Desk. Empty turns it off. The
    app reads it at launch.

    ``backend`` picks the desktop server: ``tst-cu-mcp`` (ours) or
    ``deskdive``, an outside one, for comparing the two. With ``deskdive``,
    an empty ``command`` runs ``deskdive mcp`` from PATH.

    ``skip_unchanged_frames`` lets a screenshot of a screen that has not
    changed since the model's last one come back as a short note instead
    of the same image again; the model can still ask for the picture with
    ``fresh``. Off by default: every screenshot has a picture.
    """

    command: str | list[str] = ""
    backend: Literal["tst-cu-mcp", "deskdive"] = "tst-cu-mcp"
    skip_unchanged_frames: bool = False
    browser: Literal["panel", "playwright", "mock"] = "panel"
    browser_program: str = ""
    browser_asks: bool = False
    grounding: GroundingConfig = Field(default_factory=GroundingConfig)
    accessibility: AccessibilityConfig = Field(default_factory=AccessibilityConfig)
    stop_shortcut: str = "Ctrl+Alt+Super+Period"
    local_worker_preset: str = ""
    # -1 is unlimited (modern VLMs accept multi-image prompts); 0 strips all
    # images; >=1 keeps only the newest N images for constrained local VLMs.
    max_prompt_images: int = Field(default=-1, ge=-1)

    @field_validator("local_worker_preset", mode="before")
    @classmethod
    def _strip_local_worker_preset(cls, value: object) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("local_worker_preset must be a string")
        return value.strip()

    @field_validator("command", mode="before")
    @classmethod
    def _coerce_command(cls, value: Any) -> str | list[str]:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return [str(item) for item in value]
        raise ValueError("command must be a string or a list of arguments")


class RemoteConfig(BaseModel):
    """Opt-in Tailscale bind (TD-3601). Empty is off — loopback only.

    ``port`` pins the listener port (TD-5005). 0 means the port the
    listener last used while remote attach was on, else a random one.
    Unknown keys are refused (TD-5160, TD-5399): ignored, a misspelt key
    here was dropped without a word.
    """

    model_config = ConfigDict(extra="forbid")

    bind: str = ""
    port: int = 0

    @field_validator("bind")
    @classmethod
    def _strip_bind(cls, value: str) -> str:
        return value.strip()

    @field_validator("port")
    @classmethod
    def _port_range(cls, value: int) -> int:
        if value != 0 and not 1024 <= value <= 65535:
            raise ValueError("remote.port must be 0 or between 1024 and 65535")
        return value


class VoiceConfig(BaseModel):
    """Optional speech-to-text endpoint for hold-to-talk (TD-4701).

    Used when ``speech.base_url`` is empty (TD-5538). A filled URL is an
    OpenAI-compatible ``/audio/transcriptions`` root; the host comes from
    this file, never from Python. ``speech.enabled`` is the on/off.
    """

    model_config = ConfigDict(extra="forbid")

    base_url: str = ""
    credential: str = ""
    timeout_seconds: float = Field(default=30.0, gt=0)

    @field_validator("base_url")
    @classmethod
    def _strip_voice(cls, value: str) -> str:
        return value.strip()

    @field_validator("credential")
    @classmethod
    def _credential_is_a_key(cls, value: str) -> str:
        return api_key_name("voice.credential", value)


class ReadAloudConfig(BaseModel):
    """Where the read-aloud voice is downloaded from, once (TD-5509).

    Both are public by default and hold plain files, so an organisation can
    point them at its own copy. What is downloaded is pinned by checksum in
    ``read_aloud.py``; an empty address turns the download off.
    """

    model_config = ConfigDict(extra="forbid")

    model_url: str = ""
    packages_url: str = ""

    @field_validator("model_url", "packages_url")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


#: A host name or an address, and a port.
_WEBSITE = re.compile(r"(?:[a-z0-9_-]+(?:\.[a-z0-9_-]+)*|\[[0-9a-f:.]+\])(?::[0-9]{1,5})?")


class PowerConfig(BaseModel):
    """When the computer stays awake while an agent works (TD-5598)."""

    model_config = ConfigDict(extra="forbid")

    #: ``mains``: only while it is plugged in. ``always``: on battery too.
    stay_awake: Literal["mains", "always"] = "mains"


class ClosedSpaceConfig(BaseModel):
    """What commands reach from the closed-off space on Linux (TD-5592).

    The space itself is the ``sandbox`` section. This is one of its own, since an older version
    that does not know a key of ``sandbox`` holds that section at its strictest.
    """

    model_config = ConfigDict(extra="forbid")

    #: Host names, each with ``:port`` for another than 80 and 443. Counts with ``sandbox.network:
    #: allowlist``. None until the switch in Settings writes the app's own list here.
    websites: list[str] | None = None

    @field_validator("websites")
    @classmethod
    def _names_only(cls, value: list[str] | None) -> list[str] | None:
        """Each a name as in ``pypi.org``, once."""
        names = [each.strip().lower() for each in value or ()]
        for name in names:
            if not _WEBSITE.fullmatch(name):
                raise ValueError(f"{name!r} is not a website's name, as in pypi.org")
        return None if value is None else list(dict.fromkeys(names))


class EngineConfig(BaseModel):
    """Which agent loop a new session uses.

    ``native`` is the TST 3-tier OpenAI-compatible loop. ``grok`` spawns
    the installed Grok Build CLI over ACP. Auth for grok stays in the
    CLI (``~/.grok/auth.json``); this file never holds those credentials.
    Empty ``binary`` means PATH, then ``~/.grok/bin/grok``.
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["native", "grok"] = "native"
    binary: str = ""

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("binary")
    @classmethod
    def _binary(cls, value: str) -> str:
        return value.strip()


class AutonomyConfig(BaseModel):
    """Autonomy and interactive-verify settings.

    ``runtime`` / ``image`` are the rootless container used only for
    autonomous runs (TD-4301). Interactive sessions ignore those two.
    ``check_every`` is the autonomy drift-check cadence (TD-4201).
    ``verify`` is the interactive validator review after writes (TD-4204,
    spec §12.6 first sentence). It is not the autonomy supervisor.
    ``verify_max_prompt_tokens`` caps that review's estimated prompt;
    null is 60% of the validator tier's window (TD-5153).
    """

    model_config = ConfigDict(extra="forbid")

    runtime: str = Field(default="podman", min_length=1)
    image: str = Field(default="docker.io/library/alpine:3.21", min_length=1)
    check_every: int = Field(default=5, ge=1)
    verify: Literal["off", "after_write", "ask"] = "off"
    verify_max_prompt_tokens: int | None = Field(default=None, ge=1024)

    @field_validator("verify", mode="before")
    @classmethod
    def _yaml_off(cls, v: Any) -> Any:
        if v is False:
            return "off"
        return v

    @field_validator("runtime", "image")
    @classmethod
    def _strip(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be empty")
        return stripped


class McpServerConfig(BaseModel):
    """One user-listed MCP server (TD-4401).

    Listed in user-data-dir config — no dynamic discovery. HTTP
    destinations must be loopback unless this server sets
    ``allow_remote`` (TD-5136), and then https; the client refuses
    anything else before dialing. ``env`` (stdio) and ``headers`` (http) hold a literal
    that is not a secret, or ``keychain:<entry>`` (TD-5110): the token
    itself stays in the keychain and reaches only this server.
    """

    model_config = ConfigDict(extra="forbid")

    transport: Literal["stdio", "http"]
    command: list[str] = Field(default_factory=list)
    url: str = ""
    enabled: bool = True
    #: Seconds a tool call may go without a result or a progress
    #: notification (TD-5105).  None keeps the 30 s default.
    timeout_seconds: float | None = Field(default=None, gt=0)
    #: Seconds for the handshake and ``tools/list``.  None keeps 8 s.
    startup_timeout_seconds: float | None = Field(default=None, gt=0)
    #: Hard cap on one call, however much progress it reports.  None
    #: keeps 600 s.
    max_call_seconds: float | None = Field(default=None, gt=0)
    #: A stdio child's own values (TD-5110), set last.
    env: dict[str, str] = Field(default_factory=dict)
    #: TD-5424: whether this server takes ``network.proxy`` (and the
    #: proxy the daemon itself was started with). Off keeps it direct.
    use_proxy: bool = True
    #: Names of the daemon's own environment variables this stdio server
    #: needs beyond the ordinary ones every server gets (TD-5304). Passed
    #: as they are, whatever they look like: the person named them here.
    inherit_env: list[str] = Field(default_factory=list)
    #: Extra headers on every request to an http server (TD-5110).
    headers: dict[str, str] = Field(default_factory=dict)
    #: The server's tools, by the name the server gives them, that only
    #: read (TD-5123). Plan mode lets these run; every other tool of the
    #: server is refused while planning. The server's own annotations
    #: are not trusted for this, only this list.
    read_only_tools: list[str] = Field(default_factory=list)
    #: Lets an http server's ``url`` be off this machine (TD-5136). The
    #: user's explicit opt-in for this one server, as for a model endpoint
    #: (directive 1 governs what we bind, not what we dial). An off-box
    #: url must be https, since ``headers`` may carry a keychain token.
    allow_remote: bool = False

    @field_validator("read_only_tools", mode="before")
    @classmethod
    def _read_only_names(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError("read_only_tools must be a list of tool names")
        names = [v.strip() for v in value]
        if any(not n for n in names):
            raise ValueError("read_only_tools has an empty tool name")
        return names

    @field_validator("inherit_env", mode="before")
    @classmethod
    def _inherit_names(cls, value: Any) -> list[str]:
        from .mcp.child_env import NAME_RE

        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError("inherit_env must be a list of environment variable names")
        names = [v.strip() for v in value]
        bad = [n for n in names if not NAME_RE.fullmatch(n)]
        if bad:
            raise ValueError(f"inherit_env has a name that is not a variable name: {bad[0]!r}")
        return list(dict.fromkeys(names))

    @field_validator("env", mode="before")
    @classmethod
    def _env_values(cls, value: Any) -> dict[str, str]:
        return coerce_map("env", value)

    @field_validator("headers", mode="before")
    @classmethod
    def _header_values(cls, value: Any) -> dict[str, str]:
        return coerce_map("header", value)

    @field_validator("command", mode="before")
    @classmethod
    def _command_is_argv(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            raise ValueError("command must be a list of argv tokens, not a string")
        if isinstance(value, list):
            return [str(item) for item in value]
        raise ValueError("command must be a list of argv tokens")

    @field_validator("url")
    @classmethod
    def _strip_url(cls, value: str) -> str:
        return value.strip()


McpToolSearchMode = Literal["auto", "always", "off"]


class McpToolSearchConfig(BaseModel):
    """Leave MCP tool schemas out of the request until searched (TD-5127).

    ``auto`` defers them for a tier once their definitions would take
    more than ``threshold_percent`` of that tier's ``context_window``;
    ``always`` defers them whatever their size; ``off`` sends every
    schema on every call, as before.  A deferred tool loads for the
    rest of the session when the builtin ``tool_search`` finds it or
    the model calls it by name.
    """

    model_config = ConfigDict(extra="forbid")

    mode: McpToolSearchMode = "auto"
    threshold_percent: float = Field(default=10.0, gt=0, le=100)

    @field_validator("mode", mode="before")
    @classmethod
    def _yaml_bare_off(cls, value: object) -> object:
        """Read a bare YAML ``off`` as ``off``.

        PyYAML follows YAML 1.1, where an unquoted ``off`` (or ``no``,
        ``false``) is the boolean false, and ``off`` is the one way to
        turn tool search off.  A bare ``on``/``yes``/``true`` names
        neither ``auto`` nor ``always``, so it is refused with the fix.
        """
        if value is False:
            return "off"
        if value is True:
            raise ValueError("YAML reads a bare on, yes or true as true; write auto or always")
        return value


class McpConfig(BaseModel):
    """User-listed MCP servers. Empty means none — no doctor rows."""

    model_config = ConfigDict(extra="forbid")

    servers: dict[str, McpServerConfig] = Field(default_factory=dict)
    tool_search: McpToolSearchConfig = Field(default_factory=McpToolSearchConfig)
    # TD-5419: the machine policy, so the supervisor refuses what it does
    # not allow. None: loaded outside config_from_data (tests).
    _managed: ManagedPolicy | None = PrivateAttr(default=None)

    @property
    def managed(self) -> ManagedPolicy | None:
        return self._managed

    @field_validator("servers")
    @classmethod
    def _valid_server_ids(cls, value: dict[str, McpServerConfig]) -> dict[str, McpServerConfig]:
        bad = sorted(sid for sid in value if not CREDENTIAL_ID_RE.match(sid))
        if bad:
            raise ValueError(
                "mcp server id(s) must be a lowercase slug "
                f"[a-z][a-z0-9-]{{0,31}}: {', '.join(bad)}"
            )
        return value


class JudgmentsConfig(BaseModel):
    """Provider-neutral judgment features (TD-708/709/710/711, dev build).

    Everything defaults off: with all flags false the dispatch and
    autonomy paths are byte-identical to the pre-seam product.  The
    decision classifier's own fallback (TD-703) is not gated here — it
    is the seam's default connector and is always on.  ``backend``
    selects the connector: ``worker`` (the configured worker tier) or
    ``typesafe`` (a hosted typed-judgment API, opt-in; the key lives in
    the OS keychain under ``typesafe_credential``, never here).
    """

    verification: bool = False
    semantic_breaker: bool = False
    candidate_selection: bool = False
    confidence_threshold: float = 0.6
    max_state_chars: int = 2000
    backend: Literal["worker", "typesafe"] = "worker"
    # Empty means "not configured": the typesafe connector cannot run
    # without a URL and the wiring falls back to the worker tier.  The
    # real default URL ships in config.yaml — destinations live in config
    # (data), never as source literals (§2.3).
    typesafe_base_url: str = ""
    typesafe_model: str = "jev-latest"
    typesafe_credential: str = "typesafe"

    @field_validator("typesafe_credential")
    @classmethod
    def _credential_is_a_key(cls, value: str) -> str:
        return api_key_name("judgments.typesafe_credential", value)


class NetworkConfig(BaseModel):
    """How the daemon reaches the network (TD-5424, ENTERPRISE-01).

    The OS certificate store is always trusted. ``ca_file`` adds a PEM bundle
    (an inspecting proxy's root, say); ``proxy`` sends outbound requests
    through a proxy (an ``http`` or ``https`` address with a host and port).
    A loopback address never takes the proxy. The desktop shell's updater
    reads the same two keys.
    """

    model_config = ConfigDict(extra="forbid")

    ca_file: str | None = None
    proxy: str | None = None

    @field_validator("proxy")
    @classmethod
    def _proxy_url(cls, value: str | None) -> str | None:
        if not value:
            return None
        # The check parses the URL as the clients will; it lives with them,
        # so this module never imports an HTTP client (§2.3).
        from .network_trust import proxy_problem

        problem = proxy_problem(value)
        if problem:
            raise ValueError(problem)
        return value


class AuditConfig(BaseModel):
    """Where the audit log is forwarded besides audit.db (TD-5422, ENTERPRISE-02).

    ``forward``: ``off`` (the default) forwards nothing; ``jsonl`` appends each
    row, redacted, with its row hash, to a rotating owner-only ``audit.jsonl``
    in the data folder; ``oslog`` writes it to this computer's own log
    (:mod:`tstd.audit_forward`). Nothing is sent over the network.
    """

    model_config = ConfigDict(extra="forbid")

    forward: Literal["off", "jsonl", "oslog"] = "off"

    @field_validator("forward", mode="before")
    @classmethod
    def _yaml_off(cls, v: Any) -> Any:
        # YAML reads a bare ``off`` as a boolean.
        return "off" if v is False else v


LoopEnforcement = Literal["enforce", "remind", "off", "end_check"]
LoopReview = Literal["punch_list", "basic"]

GoalCheckMode = Literal["per_item", "per_change"]

#: Review rounds a turn gets before it ends anyway (TD-5485); 0 means no count.
DEFAULT_REVIEW_ROUNDS = 5


class LoopConfig(BaseModel):
    """How the native loop holds a long turn to its plan (TD-5459, TD-5466).

    ``enforce``: the todo list is asked for, pinned to every request and
    worked to the end, with review rounds until one changes nothing (or
    ``review_rounds`` have run); with
    TD-5466, the goal comes first and the work is compared with it.
    ``remind``: nothing is blocked; a one-line reminder rides on the
    next request when work has begun with no list or the list has gone
    stale. ``off``: the ``task_list`` tool is offered, nothing more.
    ``end_check``: the list is asked for and pinned, and the work is
    checked once before the turn ends. One build can run each, so they can
    be compared.

    ``review`` (TD-5482) picks how the list is written and checked in the
    modes that ask for one (``enforce``, ``end_check``). ``punch_list``:
    every concrete thing the request names is its own item with a check,
    and the review judges the whole of visual work (TD-5555), then checks
    each item by the kind of work; a round counts as checked only when it
    ran something or looked at the work. ``basic``:
    the wording and counting from before, so the two can be compared.
    ``goal_check`` (TD-5481, ``enforce`` only): ``per_item`` asks once per
    todo item, when the model marks it done, and takes "yes" only when a
    check, or a look at what was edited, came after the last edit.
    ``per_change`` asks after every step
    that changed the work and undoes a "not closer" step.
    ``review_rounds`` (TD-5485): after this many review rounds the turn
    ends even when the last one changed the work; 0 means no count.
    """

    model_config = ConfigDict(extra="forbid")

    enforcement: LoopEnforcement = "enforce"
    review: LoopReview = "punch_list"
    goal_check: GoalCheckMode = "per_item"
    review_rounds: int = Field(default=DEFAULT_REVIEW_ROUNDS, ge=0)

    @field_validator("enforcement", mode="before")
    @classmethod
    def _yaml_off(cls, v: Any) -> Any:
        # YAML reads a bare ``off`` as a boolean (TD-5537). A bare ``on``
        # names none of the modes, so it is refused with the words to write.
        if v is True:
            raise ValueError(
                "YAML reads a bare on, yes or true as true; write enforce, remind or end_check"
            )
        return "off" if v is False else v


class ToolsConfig(BaseModel):
    """Which tools every request carries (TD-5483).

    ``core_set`` on: the core builtins (files, shell and its jobs, the web,
    the todo list, ask_user, send_file) go in every request, and the browser
    tools while the browser is there; every other tool is named in
    ``tool_search``'s description and loads when the model asks for it, or
    when plan mode, a skill, Ultracode or an ``@worker`` message needs it. A
    model with a small window starts with fewer (:mod:`tstd.small_window`).
    Off sends every tool, as before. A tier's ``deferred_tools`` applies
    either way.
    One build can run each, so they can be compared.
    """

    model_config = ConfigDict(extra="forbid")

    core_set: bool = True


class ModelConfig(BaseModel):
    """Top-level model configuration loaded from config.yaml."""

    # TD-5399: a top-level key this build does not know is caught, then
    # ignored and named (or, for a safety section, handled as one), not
    # dropped without a word.
    model_config = ConfigDict(extra="forbid")

    # UPGRADE-02: keys this build does not know (a newer build's settings,
    # or a typo), ignored at load and named in the window. Dotted paths.
    _unknown_keys: list[str] = PrivateAttr(default_factory=list)

    # TD-5399: what a newer version's unknown safety settings turned off or
    # on here, each a sentence for the banner and Doctor.
    _fail_closed: list[str] = PrivateAttr(default_factory=list)

    # TD-5419: the machine policy this config was loaded under, the keys
    # it pinned over a value the person's file set, and what a policy file
    # that could not be read closed (one sentence each).
    _managed: ManagedPolicy | None = PrivateAttr(default=None)
    _managed_overrides: list[str] = PrivateAttr(default_factory=list)
    _managed_closed: list[str] = PrivateAttr(default_factory=list)
    _managed_refused: list[str] = PrivateAttr(default_factory=list)

    @property
    def managed(self) -> ManagedPolicy:
        return self._managed or NO_POLICY

    @property
    def managed_overrides(self) -> list[str]:
        return list(self._managed_overrides)

    @property
    def managed_closed(self) -> list[str]:
        return list(self._managed_closed)

    @property
    def managed_refused(self) -> list[str]:
        """Services the policy's model_hosts turned off at load, a sentence each."""
        return list(self._managed_refused)

    @property
    def unknown_keys(self) -> list[str]:
        return list(self._unknown_keys)

    @property
    def fail_closed(self) -> list[str]:
        return list(self._fail_closed)

    def closed(self, section: str) -> bool:
        """Whether a newer version's unknown *section* setting closed it (TD-5399),
        or a managed policy file that could not be read (TD-5419)."""
        if self.managed.broken and section in STRICT_SECTIONS:
            return True
        return bool(self._fail_closed) and any(
            k == section or k.startswith(section + ".") for k in self._unknown_keys
        )

    @property
    def policy_closed(self) -> bool:
        """Every tool asks: a newer version's unknown ``policy`` key (TD-5399),
        or a managed policy file that could not be read (TD-5419)."""
        if self.managed.broken:
            return True
        return bool(self._fail_closed) and any(
            k == "policy" or k.startswith("policy.") for k in self._unknown_keys
        )

    # Empty is a valid catalog (TD-5172): a new install has no model yet,
    # and the first-run walkthrough adds one.
    presets: dict[str, Preset] = Field(default_factory=dict)
    active_preset: str = DEFAULT_PRESET
    credentials: dict[str, CredentialConfig] = Field(default_factory=dict)
    search: SearchConfig = Field(default_factory=SearchConfig)
    # Servers "Find models on this computer" asks (TD-5180). The shipped
    # list is in config.yaml; the loader fills it into older copies.
    local_servers: list[LocalServerConfig] = Field(default_factory=list)
    embeddings: EmbeddingsConfig = Field(default_factory=EmbeddingsConfig)
    project_context: ProjectContextConfig = Field(default_factory=ProjectContextConfig)
    steering: SteeringConfig = Field(default_factory=SteeringConfig)
    session: SessionConfig = Field(default_factory=SessionConfig)
    clear_tool_results: ClearToolResultsConfig = Field(default_factory=ClearToolResultsConfig)
    compaction: CompactionConfig = Field(default_factory=CompactionConfig)
    consult: ConsultConfig = Field(default_factory=ConsultConfig)
    delegate: DelegateConfig = Field(default_factory=DelegateConfig)
    # TD-5459: how a long turn is held to its plan.
    loop: LoopConfig = Field(default_factory=LoopConfig)
    # TD-5483: a core tool set in every request, the rest on demand.
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    workflow: WorkflowConfig = Field(default_factory=WorkflowConfig)
    # How many calls one model server answers at once, daemon-wide (TD-5269).
    model_concurrency: ModelConcurrencyConfig = Field(default_factory=ModelConcurrencyConfig)
    model_refresh: ModelRefreshConfig = Field(default_factory=ModelRefreshConfig)
    # Model names that take images, for a tier with no ``vision`` line whose
    # host has not said (TD-5435). fnmatch patterns. The shipped list is in
    # config.yaml; the loader fills it into older copies.
    vision_models: list[Annotated[str, Field(min_length=1)]] = Field(default_factory=list)
    # Where a request has to ask for prompt caching (TD-5526); the first
    # rule that fits counts. The shipped list is in config.yaml; the loader
    # fills it into older copies.
    prompt_caching: list[PromptCachingRule] = Field(default_factory=list)
    # Whose prompt is kept warm while a turn waits (TD-5596, keep_warm.py): only
    # models it was measured with. The shipped list is in config.yaml, as above.
    keep_prompt_warm: list[KeepPromptWarmRule] = Field(default_factory=list)
    shell: ShellConfig = Field(default_factory=ShellConfig)
    sandbox: SandboxDefaults = Field(default_factory=SandboxDefaults)
    provider_retry: ProviderRetryConfig = Field(default_factory=ProviderRetryConfig)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    worktree: WorktreeConfig = Field(default_factory=WorktreeConfig)
    code_feed: CodeFeedConfig = Field(default_factory=CodeFeedConfig)
    computer_use: ComputerUseConfig = Field(default_factory=ComputerUseConfig)
    judgments: JudgmentsConfig = Field(default_factory=JudgmentsConfig)
    remote: RemoteConfig = Field(default_factory=RemoteConfig)
    notify: NotifyConfig = Field(default_factory=NotifyConfig)
    connectors: ConnectorsConfig = Field(default_factory=ConnectorsConfig)
    speech: SpeechConfig = Field(default_factory=SpeechConfig)
    autonomy: AutonomyConfig = Field(default_factory=AutonomyConfig)
    engine: EngineConfig = Field(default_factory=EngineConfig)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)
    # Where the read-aloud voice comes from (TD-5509).
    read_aloud: ReadAloudConfig = Field(default_factory=ReadAloudConfig)
    # TD-5598: whether the computer stays awake on battery too.
    power: PowerConfig = Field(default_factory=PowerConfig)
    # TD-5592: the websites that commands in the closed-off space reach.
    closed_space: ClosedSpaceConfig = Field(default_factory=ClosedSpaceConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    # User hooks (TD-5134). A workspace's own ``hooks`` apply once trusted.
    hooks: HooksConfig = Field(default_factory=HooksConfig)
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    # TD-5422: the audit log forwarded to a file or the OS log; off by default.
    audit: AuditConfig = Field(default_factory=AuditConfig)
    # Language servers (TD-5139). User config only; none by default.
    lsp: LspConfig = Field(default_factory=LspConfig)

    @field_validator("credentials")
    @classmethod
    def _valid_credential_ids(
        cls, value: dict[str, CredentialConfig]
    ) -> dict[str, CredentialConfig]:
        reserved = sorted(RESERVED_CREDENTIAL_IDS & set(value))
        if reserved:
            raise ValueError(
                f"credential id(s) reserved for other keychain accounts: {', '.join(reserved)}"
            )
        bad = sorted(cid for cid in value if not CREDENTIAL_ID_RE.match(cid))
        if bad:
            raise ValueError(
                f"credential id(s) must be a lowercase slug "
                f"[a-z][a-z0-9-]{{0,31}}: {', '.join(bad)}"
            )
        return value

    @model_validator(mode="before")
    @classmethod
    def _null_presets_is_empty(cls, data: Any) -> Any:
        # ``presets:`` with nothing under it parses as None.
        if isinstance(data, dict):
            if data.get("presets") is None and "presets" in data:
                data = {**data, "presets": {}}
            if data.get("active_preset") is None and "active_preset" in data:
                data = {**data, "active_preset": ""}
            if data.get("local_servers") is None and "local_servers" in data:
                data = {**data, "local_servers": []}
            if data.get("vision_models") is None and "vision_models" in data:
                data = {**data, "vision_models": []}
            if data.get("prompt_caching") is None and "prompt_caching" in data:
                data = {**data, "prompt_caching": []}
            if data.get("keep_prompt_warm") is None and "keep_prompt_warm" in data:
                data = {**data, "keep_prompt_warm": []}
        return data

    @model_validator(mode="after")
    def _preset_overrides_fit(self) -> ModelConfig:
        """An entry's ``overrides`` must merge with the global sections (TD-5234).

        Each key has its own limits already. This catches what only the
        merged section can show, at load, where the message names the entry,
        instead of at the moment a chat switches to it.
        """
        for name, preset in self.presets.items():
            try:
                merged_sections(self, preset.overrides)
            except ValueError as e:
                raise ValueError(f"presets.{name}.overrides: {e}") from e
        return self

    @model_validator(mode="after")
    def _active_preset_falls_back(self) -> ModelConfig:
        """A missing or unknown ``active_preset`` lands on the first preset.

        An old config can name a preset the user since removed; refusing to
        load would lock them out of Settings, where they would fix it. An
        empty catalog keeps it empty: no model is set up yet (TD-5172).
        """
        if self.active_preset not in self.presets:
            self.active_preset = next(iter(self.presets), "")
        return self

    def has_model(self) -> bool:
        """Whether any model is set up, i.e. the active preset exists."""
        return self.active_preset in self.presets

    @model_validator(mode="after")
    def _slots_are_not_shared(self) -> ModelConfig:
        """One shortcut picks one entry (TD-5236)."""
        taken: dict[int, str] = {}
        for name, preset in self.presets.items():
            if preset.slot is None:
                continue
            if preset.slot in taken:
                raise ValueError(
                    f"presets.{name}.slot: slot {preset.slot} is already "
                    f"presets.{taken[preset.slot]}'s; give each entry its own"
                )
            taken[preset.slot] = name
        return self

    def preset_group(self, name: str) -> str:
        """The picker section entry *name* sits in (TD-5236).

        Its own ``group`` when it names one. Otherwise ``Grok`` for an
        entry on the Grok engine, ``Local`` when every role is served on
        this computer, and ``API`` for the rest. A server on the local
        network is not this computer, so it reads ``API`` unless the entry
        says ``group: Local``: only the person knows it is theirs.
        """
        preset = self.presets.get(name)
        if preset is None:
            return GROUP_API
        if preset.group is not None:
            return preset.group
        if preset.engine == "grok":
            return GROUP_GROK
        tiers = preset.tier_map().values()
        if tiers and all(is_loopback_url(resolve_base_url(self, tier)) for tier in tiers):
            return GROUP_LOCAL
        return GROUP_API

    def preset_engine(self, name: str) -> Literal["native", "grok"]:
        """The engine a chat on entry *name* uses: its own, else ``engine.kind`` (TD-5239)."""
        preset = self.presets.get(name)
        if preset is not None and preset.engine is not None:
            return preset.engine
        return self.engine.kind

    @model_validator(mode="after")
    def _bound_credentials_exist(self) -> ModelConfig:
        known = set(self.credentials) | {DEFAULT_CREDENTIAL_ID}
        for preset_name, preset in self.presets.items():
            for tier_name, tier in preset.tier_map().items():
                bound = [(f"presets.{preset_name}.{tier_name}", tier.credential)]
                bound += [
                    (f"presets.{preset_name}.{tier_name}.fallbacks[{i}]", backup.credential)
                    for i, backup in enumerate(tier.fallbacks)
                ]
                for where, cid in bound:
                    if cid is not None and cid not in known:
                        raise ValueError(f"{where}.credential {cid!r} is not a declared credential")
        return self

    def fallback_bindings(self, credential_id: str) -> list[str]:
        """Where a backup endpoint uses *credential_id* (TD-5120).

        Settings can unbind a key from a tier, but backups live in the
        file only, so a key a backup names must not be deleted under it.
        """
        return [
            f"presets.{preset_name}.{tier_name}.fallbacks[{i}]"
            for preset_name, preset in self.presets.items()
            for tier_name, tier in preset.tier_map().items()
            for i, backup in enumerate(tier.fallbacks)
            if backup.credential == credential_id
        ]

    def tier(self, name: TierName) -> TierConfig:
        """Get the tier config for the active preset."""
        return self.tiers()[name]

    def tiers(self) -> dict[TierName, TierConfig]:
        """Get all tier configs for the active preset.

        With an empty catalog (TD-5172) every tier is a keyless loopback
        stand-in that is never contacted: ``resolve_tier_slugs`` fails the
        turn with the "add a model" fix before any request is built. Code
        that only reads windows or prices keeps working on a first run.
        """
        preset = self.presets.get(self.active_preset)
        # An ``engine: grok`` entry may name no model (TD-5239). It gets the
        # same stand-ins: a Grok chat never asks TST Desk's router for one.
        own = preset.tier_map() if preset is not None else {}
        if not own:
            return {name: _no_model_tier() for name in TIER_NAMES}
        return own

    def native_default(self) -> str | None:
        """The entry whose model does work no chat owns, or None (TD-5239).

        Memory distill and the doctor's probe run on TST Desk's own client
        whatever engine a chat used. They take the active entry when it
        names a model, else the first entry that does. None means there is
        no such model, and that work is skipped.
        """
        active = self.presets.get(self.active_preset)
        if active is not None and active.has_tiers:
            return self.active_preset
        return next((name for name, entry in self.presets.items() if entry.has_tiers), None)

    def local_default(self) -> str | None:
        """Like ``native_default``, among entries whose models are all on this computer.

        Every role of the entry, and every backup, must call a loopback
        server, so nothing it is given leaves the computer (TD-5303). None
        when there is none.
        """

        if self.entry_is_local(self.active_preset):
            return self.active_preset
        return next((name for name in self.presets if self.entry_is_local(name)), None)

    def entry_is_local(self, name: str) -> bool:
        """Every role of entry *name*, and every backup, calls a server on this computer."""
        entry = self.presets.get(name)
        if entry is None or not entry.has_tiers:
            return False
        tiers = [t for tier in entry.tier_map().values() for t in (tier, *tier.fallbacks)]
        return all(is_loopback_url(resolve_base_url(self, tier)) for tier in tiers)

    def requires_api_key(self) -> bool:
        """Whether the active preset will send at least one key (TD-1801, TD-1717).

        True when any tier is off-box (unbound remotes still use
        ``openrouter``) or a loopback tier is bound to a named key.
        Conservative on purpose: a mixed preset never degrades into an
        unauthenticated remote call.
        """
        if not self.has_model():
            return False
        return any(resolve_credential_id(t, self) is not None for t in self.tiers().values())


class ConfigError(Exception):
    """Raised when the model configuration is invalid or missing.

    ``field`` is the form field at fault, when a person typed the value and
    the words are about that one field (TD-5537).
    """

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


NO_MODEL_MESSAGE = "No model is set up yet"
NO_MODEL_FIX = "Add one in Settings → Models → Add a model."

# The discard port on loopback: a stand-in that is never sent anything.
_NO_MODEL_BASE_URL = "http://127.0.0.1:9/v1"


def _no_model_tier() -> TierConfig:
    """The stand-in tier while no model is set up (TD-5172)."""
    return TierConfig(
        base_url=_NO_MODEL_BASE_URL,
        input_price=0.0,
        output_price=0.0,
        cache_read_price=0.0,
        context_window=32768,
        max_output_tokens=4096,
    )


def _retire_stand_in_browser(data: dict[str, Any]) -> None:
    """Read an old copy's ``computer_use.browser: mock`` as ``panel`` (TD-5471).

    ``mock`` was the shipped default until TST Desk had its own browser, so
    every copy of config.yaml made before then says it, and it never opened
    a page (CU-09): nobody chose it for what it did. The file is not changed.
    """
    section = data.get("computer_use")
    if isinstance(section, dict) and section.get("browser") == "mock":
        data["computer_use"] = {**section, "browser": "panel"}


def _merge_shipped_credential_hosts(data: dict[str, Any], shipped: dict[str, Any]) -> None:
    """Fill missing credential hosts from the shipped catalog (TD-1718).

    A user ``credentials:`` block is not replaced — that would drop their
    names. Missing shipped ids are added; a shipped id with no ``base_url``
    inherits the shipped host so a rename of OpenRouter keeps the endpoint.
    """
    shipped_creds = shipped.get("credentials")
    if not isinstance(shipped_creds, dict):
        return
    user_creds = data.get("credentials")
    if not isinstance(user_creds, dict):
        data["credentials"] = {
            cid: dict(row) if isinstance(row, dict) else row for cid, row in shipped_creds.items()
        }
        return
    for cid, row in shipped_creds.items():
        if not isinstance(row, dict):
            continue
        existing = user_creds.get(cid)
        if not isinstance(existing, dict):
            user_creds[cid] = dict(row)
            continue
        if not str(existing.get("base_url") or "").strip() and row.get("base_url"):
            existing["base_url"] = row["base_url"]


def config_text(path: Path) -> str:
    """The text of a config file, raising ConfigError when it cannot be read as text."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"Failed to read config file {path}: {e}") from e


def _load_yaml(path: Path) -> dict[str, Any]:
    """Load and parse a YAML file, raising ConfigError on failure."""
    text = config_text(path)
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ConfigError(f"Invalid YAML in {path}: {e}") from e

    if not isinstance(data, dict):
        raise ConfigError(f"Config file {path} must contain a mapping at the top level")

    return data


def default_config_yaml() -> str:
    """Return the shipped default config.yaml as a string."""
    return resources.files("tstd").joinpath(_DEFAULT_CONFIG_RESOURCE).read_text(encoding="utf-8")


def config_yaml_path(data_dir: Path | None = None) -> Path:
    """``config.yaml`` for a daemon data directory, or the library default.

    ``None`` is ``user_data_dir() / "config.yaml"`` — callers that have no
    daemon. A daemon passes the directory it was started with, including
    when that directory is the platform default, so an explicit
    ``--data-dir`` is never resolved by calling this with ``None``.
    """
    root = data_dir if data_dir is not None else user_data_dir()
    return root / "config.yaml"


def _seed_source() -> Traversable:
    """The file a new user config is copied from: the shipped default.

    One seam so the test suite can seed its throwaway configs with a model
    catalog, since none ships (TD-5172).
    """
    return resources.files("tstd").joinpath(_DEFAULT_CONFIG_RESOURCE)


#: What a reader or a writer of a config.yaml that went away is told (TD-5536).
CONFIG_GONE = "config.yaml is missing"

#: The files whose settings this process runs on, from the file or from its last
#: good copy. One that goes missing after that was taken away from outside. The
#: shipped defaults in its place would be loaded over the settings in use, and
#: copied over ``config.yaml.last-good``.
_loaded_files: set[Path] = set()


def runs_on(config_path: Path) -> None:
    """This process runs on the settings of *config_path* from here on."""
    _loaded_files.add(config_path)


def ensure_user_config(path: Path | None = None) -> Path:
    """Copy the shipped default config to the resolved path if missing.

    The last copy that worked goes there instead when there is one (TD-5542).
    :class:`ConfigError` when this process had loaded the file before.

    Returns that path. ``None`` is the library file
    (:func:`config_yaml_path`). Both streams are closed before return,
    including when the copy raises: an unclosed handle is reported later
    as ``ResourceWarning`` when it is collected (TD-4835).
    """
    config_path = path if path is not None else config_yaml_path()
    if not config_path.exists():
        if config_path in _loaded_files:
            raise ConfigError(CONFIG_GONE)
        config_path.parent.mkdir(parents=True, exist_ok=True)
        from .config_recovery import put_good_back

        if put_good_back(config_path):
            return config_path
        source = _seed_source()
        # Closed to others from the start, as every later write leaves it (TD-5569).
        config_path.touch(mode=0o600)
        with source.open("rb") as src, config_path.open("wb") as dst:
            shutil.copyfileobj(src, dst)
    return config_path


def load_config(path: Path | None = None) -> ModelConfig:
    """Load and validate the model configuration.

    Args:
        path: Explicit config path. Defaults to the user config file,
            which is created from the shipped default if missing.

    Returns:
        The validated ``ModelConfig``.

    Raises:
        ConfigError: If the file is missing, invalid YAML, or fails
            validation. Messages name the offending key.
    """
    config_path = ensure_user_config(path)
    config = config_from_data(_load_yaml(config_path), config_path)
    runs_on(config_path)
    return config


# Top-level sections a user copy from before they existed is given from the
# shipped file at load, without rewriting theirs. Settings → Configuration
# (TD-5203) copies the same block into the file before editing one of its
# keys, so the keys beside it keep the values they had.
FILLED_FROM_SHIPPED: tuple[str, ...] = (
    "search",
    "embeddings",
    "project_context",
    "steering",
    "session",
    "clear_tool_results",
    "compaction",
    "consult",
    "scheduler",
    "computer_use",
    "remote",
    "notify",
    "speech",
    "autonomy",
    "engine",
    "voice",
    "read_aloud",
    "mcp",
    "credentials",
    "local_servers",
    "vision_models",
    "prompt_caching",
    "keep_prompt_warm",
)


def config_from_data(data: dict[str, Any], source: Path) -> ModelConfig:
    """Fill, merge and validate parsed config data exactly as ``load_config`` does.

    Split out so a would-be file (TD-5203) is judged by the same rules as
    the file the daemon loads, before anything is written. *data* is
    filled in place; *source* only names the file in error messages.

    Raises:
        ConfigError: The data fails validation. The message names the key.
    """
    policy = read_policy()
    try:
        return _config_from_data(data, source, policy)
    except ConfigError as e:
        if not policy.leaves():
            raise
        # TD-5419: a lock that does not fit this config.yaml (a pinned key
        # of a preset it does not have, say) must not stop the daemon: the
        # policy fails closed instead, and the person's file still loads.
        broken = dataclasses.replace(
            policy,
            state="broken",
            reason=f"its locks do not fit this computer's config.yaml ({e})",
            line=None,
            lock={},
            # Only a pinned network value that does not load is dropped; the
            # valid ones still hold, as in the updater (review round 6). The
            # updater fails its check on a dropped one: closed, not open.
            scan=dataclasses.replace(policy.scan, network=_loadable_pins(policy.scan.network)),
        )
        return _config_from_data(data, source, broken)


def _config_from_data(data: dict[str, Any], source: Path, policy: ManagedPolicy) -> ModelConfig:
    shipped: dict[str, Any] | None = None
    # The person's own values, before the shipped sections fill in.
    raw_before = copy.deepcopy(data)

    def _shipped() -> dict[str, Any]:
        nonlocal shipped
        if shipped is None:
            loaded = yaml.safe_load(default_config_yaml())
            shipped = loaded if isinstance(loaded, dict) else {}
        return shipped

    for key in FILLED_FROM_SHIPPED:
        if key in data:
            continue
        value = _shipped().get(key)
        # local_servers (TD-5180) and vision_models (TD-5435) are lists.
        if isinstance(value, dict | list):
            data[key] = value

    _merge_shipped_credential_hosts(data, _shipped())
    _retire_stand_in_browser(data)

    # TD-5419: the machine policy pins its keys over what the file says.
    # The file is never changed; *data* keeps the person's own values.
    yours = {key: _get_path(raw_before, key.split(".")) for key in policy.leaves()}

    # UPGRADE-02: a key this build does not know is ignored and named, not
    # a refusal to start; every key it does know keeps its full validation.
    # The file itself is never changed here, so the key survives.
    candidate: dict[str, Any] = data
    pinned = {k: v for k, v in policy.leaves().items() if k not in SPECIAL_LOCKS}
    if pinned:
        candidate = copy.deepcopy(data)
        for key, value in pinned.items():
            set_path(candidate, key.split("."), value)
    unknown: list[str] = []
    # TD-5399: a strict section's unknown key is tolerated only in data a
    # newer version wrote, and then the section fails closed.
    newer = newer_writer()
    for _ in range(_MAX_UNKNOWN_PASSES):
        try:
            config = ModelConfig.model_validate(candidate)
        except ValidationError as e:
            errors = e.errors()
            extras = [err for err in errors if _ignorable(err["loc"], err["type"])]
            if len(extras) < len(errors):
                raise _config_error(e, source) from e
            stripped = copy.deepcopy(candidate)
            if not all(_drop_path(stripped, err["loc"]) for err in extras):
                raise _config_error(e, source) from e
            unknown += [".".join(str(p) for p in err["loc"]) for err in extras]
            candidate = stripped
            continue
        config._unknown_keys = unknown
        if newer is not None:
            config._fail_closed = _close_sections(config, unknown, newer)
        _apply_managed(config, policy, yours)
        if unknown:
            _config_log.warning(
                "config.yaml has keys this version does not know; they are ignored",
                extra={"extra_fields": {"keys": unknown}},
            )
        return config
    raise ConfigError(f"Invalid model configuration in {source}: too many unknown keys")


_MAX_UNKNOWN_PASSES = 8


#: Sections where an ignored, misspelt off switch would leave something on
#: that the person meant to turn off (TD-5160), so an unknown key there stays
#: an error at load.
STRICT_SECTIONS = frozenset({"shell", "sandbox", "policy", "remote"})


def _ignorable(loc: tuple[int | str, ...], kind: str) -> bool:
    """An unknown key a newer build may have written, not a refusal on purpose.

    A preset's ``overrides`` is a whitelist (what one model entry may change)
    and a :data:`STRICT_SECTIONS` key may be a misspelt off switch, so both
    stay errors (TD-5160), unless a newer version wrote this data (TD-5399):
    then an override is ignored and named, and a strict section fails closed.
    """
    if kind != "extra_forbidden":
        return False
    if "overrides" in loc or (loc and loc[0] in STRICT_SECTIONS):
        return tolerated(".".join(str(p) for p in loc))
    return True


def _close_sections(config: ModelConfig, unknown: list[str], newer: str) -> list[str]:
    """Run each strict section with an unknown key at its most restrictive setting.

    The manager's rule for TD-5399: ignoring a newer version's key there could
    drop a restriction it added, so the section closes instead. Returns one
    sentence per section, naming the key and the effect.
    """
    by_section: dict[str, list[str]] = {}
    for key in unknown:
        head = key.split(".", 1)[0]
        if head in STRICT_SECTIONS:
            by_section.setdefault(head, []).append(key)
    effects: list[str] = []
    for section, keys in sorted(by_section.items()):
        named = ", ".join(keys)
        effect = _close_section(config, section)
        effects.append(
            f"{effect[0].upper()}{effect[1:]} because this data was written by TST Desk "
            f"{newer}, whose setting {named} this version does not know."
        )
    return effects


def _loadable_pins(pins: dict[str, str | None]) -> dict[str, str | None]:
    """The network pins that load on their own."""
    kept: dict[str, str | None] = {}
    for key, value in pins.items():
        try:
            NetworkConfig.model_validate({key: value})
        except ValidationError:
            continue
        kept[key] = value
    return kept


def _close_section(config: ModelConfig, section: str) -> str:
    """Set one strict section to its most restrictive; what that does, as a phrase."""
    if section == "shell":
        config.shell.read_only.enabled = False
        return "no shell command runs without asking"
    if section == "sandbox":
        # Its strictest (audit of 0.5.12): required, so a partial sandbox
        # refuses rather than asks.
        config.sandbox.default = "require"
        config.sandbox.on_partial = "refuse"
        config.sandbox.auto_allow = False
        config.sandbox.network = "deny"
        config.sandbox._locked = True
        return (
            "the closed-off space is required, with no network, nothing auto-allowed, "
            "and one that only partly holds refuses"
        )
    if section == "remote":
        config.remote.bind = ""
        return "remote attach is off"
    # policy: no user-level section here; the daemon reads this list
    return "every tool asks for approval (skip all approvals is off)"


def _apply_managed(config: ModelConfig, policy: ManagedPolicy, yours: dict[str, Any]) -> None:
    """Record the machine policy on *config*; close everything when it is unreadable."""
    pinned, preset = policy.pinned("active_preset")
    if pinned and preset not in config.presets:
        # A model this computer does not have: the policy fails closed
        # (config_from_data's fallback) rather than fall back quietly.
        raise ConfigError(f"lock.active_preset names {preset!r}, a model this computer lacks")
    config._managed = policy
    config.mcp._managed = policy
    # Services that are not a preset but post to a host: one the policy does
    # not allow is turned off at load, so no caller reaches it (review of
    # TD-5419: embeddings and TypeSafe judgments ignored model_hosts).
    refused: list[str] = []
    embeddings = config.embeddings
    if embeddings.enabled and embeddings.base_url and not policy.host_allowed(embeddings.base_url):
        embeddings.enabled = False
        refused.append("Embeddings are off: their host is not one your organisation allows.")
    judgments = config.judgments
    if judgments.backend == "typesafe" and not policy.host_allowed(judgments.typesafe_base_url):
        judgments.backend = "worker"
        refused.append(
            "Judgments use the worker model: the TypeSafe host is not one your organisation allows."
        )
    speech = config.speech
    if speech.enabled and speech.base_url and not policy.host_allowed(speech.base_url):
        speech.enabled = False
        refused.append("Hold to talk is off: its host is not one your organisation allows.")
    voice = config.voice
    if voice.base_url.strip() and not policy.host_allowed(voice.base_url):
        voice.base_url = ""
        refused.append(
            "The server in voice.base_url is not used for dictation: its host is not one "
            "your organisation allows."
        )
    aloud = config.read_aloud
    if not all(policy.host_allowed(u) for u in (aloud.model_url, aloud.packages_url) if u):
        # No line for managed_refused: this is the shipped default, not something
        # the person set, and the speaker button says why when it is used.
        aloud.model_url = aloud.packages_url = ""
    grounding = config.computer_use.grounding
    if grounding.base_url.strip() and not policy.host_allowed(grounding.base_url):
        grounding.base_url = ""
        refused.append(
            "Desktop clicks are not checked by a vision model: its host is not one "
            "your organisation allows."
        )
    config._managed_refused = refused
    if policy.active:
        config._managed_overrides = [
            key
            for key, value in yours.items()
            if key not in SPECIAL_LOCKS and value is not _MISSING and value != policy.leaves()[key]
        ]
        return
    if not policy.broken:
        return
    where = f"{policy.path}" + (f", line {policy.line}" if policy.line else "")
    because = f" because your organisation's policy file ({where}) could not be read."
    closed = [_close_section(config, section) for section in sorted(STRICT_SECTIONS)]
    closed.append("no chat can start and no MCP server runs")
    if not policy.updates_readable:
        closed.append("automatic updates are off")
    config._managed_closed = [f"{e[0].upper()}{e[1:]}{because}" for e in closed]


_MISSING = object()


def _get_path(data: Any, parts: list[str]) -> Any:
    """``data[a][b]...``, or :data:`_MISSING` when any step is absent."""
    node = data
    for part in parts:
        if not isinstance(node, dict) or part not in node:
            return _MISSING
        node = node[part]
    return node


def _config_error(e: ValidationError, source: Path) -> ConfigError:
    """Pydantic errors as an actionable message naming each key."""
    details = "; ".join(
        f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()
    )
    return ConfigError(f"Invalid model configuration in {source}: {details}")


def _drop_path(data: Any, loc: tuple[int | str, ...]) -> bool:
    """Remove the key at *loc* from nested dicts and lists; False when it is not there."""
    node = data
    for part in loc[:-1]:
        try:
            node = node[part]
        except (KeyError, IndexError, TypeError):
            return False
    if loc and isinstance(node, dict) and loc[-1] in node:
        del node[loc[-1]]
        return True
    return False


@lru_cache(maxsize=1)
def cached_config(path: Path | None = None) -> ModelConfig:
    """Load config once per process; invalidate with ``cached_config.cache_clear()``."""
    return load_config(path)
