"""Telegram's Bot API: a message to the saved chat (TD-4707), and the calls that alerts
with buttons need (TD-5599, ``telegram_alerts.py``).

Hermes shape: one ``send(config, message)``. Destination host comes from
``notify.telegram.host`` in the user config. The bot URL is a keychain
secret (``https://<host>/bot<token>/sendMessage?chat_id=<id>``) and is
never written to yaml, logs, or the audit database. ``chat_id`` lives
in that URL's query so the yaml shape stays ``enabled`` / ``host`` /
``timeout_seconds`` like Slack.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

from ..alert_text import message_for
from ..keychain import KeychainError, get_telegram_bot_url
from ..late import httpx
from ..logging import get_logger
from ..named_secrets import without_named_secrets
from ..net import direct_transport
from ..protocol import DaemonEvent

if TYPE_CHECKING:
    from ..config import ModelConfig

log = get_logger("tstd.notify.telegram")


def _destination(config: ModelConfig, bot_url: str) -> tuple[str, str] | None:
    """Return ``(post_url, chat_id)`` when the host matches config."""
    telegram = config.notify.telegram
    if not telegram.enabled:
        return None
    host = telegram.host.strip()
    if not host or not bot_url.strip():
        return None
    parsed = urlsplit(bot_url)
    if parsed.scheme not in ("http", "https"):
        log.warning("telegram notify skipped: bot URL is not http(s)")
        return None
    if (parsed.hostname or "").casefold() != host.casefold():
        log.warning("telegram notify skipped: bot host is not the configured destination")
        return None
    chat_ids = parse_qs(parsed.query).get("chat_id", [])
    chat_id = chat_ids[0].strip() if chat_ids else ""
    if not chat_id:
        log.warning("telegram notify skipped: chat_id missing from keychain URL")
        return None
    dest = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    return dest, chat_id


async def send(
    config: ModelConfig,
    message: str,
    *,
    bot_url: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """POST *message* to Telegram ``sendMessage``.

    No-op when Telegram is off, the destination host is unset, the
    keychain URL's host is not ``notify.telegram.host``, or ``chat_id``
    is missing. Operational failures are logged without the URL and
    never raised.
    """
    if not config.notify.telegram.enabled:
        return
    url = bot_url
    if url is None:
        try:
            url = await get_telegram_bot_url()
        except KeychainError:
            log.warning("telegram notify skipped: bot URL missing from keychain")
            return
    dest = _destination(config, url)
    if dest is None:
        return
    post_url, chat_id = dest
    timeout = config.notify.telegram.timeout_seconds
    try:
        async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
            text = without_named_secrets(message)
            response = await client.post(post_url, json={"chat_id": chat_id, "text": text})
            response.raise_for_status()
    except httpx.HTTPError:
        # httpx error text often includes the request URL — do not log it.
        log.warning("telegram notify failed")


@dataclass(frozen=True)
class Bot:
    """The bot and the chat it writes to. Its address holds the token, so it is never shown."""

    address: str = field(repr=False)
    chat_id: str = field(repr=False)
    timeout: float

    @property
    def private(self) -> bool:
        """The chat is with one person: a group's number is negative, a channel has a name."""
        return self.chat_id.isdecimal()

    @property
    def key(self) -> str:
        """Which bot and chat this is. Of the token only the bot's public number counts."""
        host, _, token = self.address.rpartition("/")
        said = f"{host} {token.partition(':')[0]} {self.chat_id}"
        return hashlib.sha256(said.encode()).hexdigest()[:16]


class BotError(Exception):
    """A call that Telegram refused with ``code``, or that had no answer (0).

    It says nothing else: an address, and httpx's own text, hold the token.
    """

    def __init__(self, code: int, wait: float = 0.0) -> None:
        super().__init__(f"telegram answered {code}" if code else "no answer from telegram")
        self.code = code
        #: How long Telegram asks to wait before the next call.
        self.wait = wait

    @property
    def final(self) -> bool:
        """Asked again it would say the same."""
        return 400 <= self.code < 500 and self.code != 429


async def saved_url() -> str | None:
    """What the person put into the key store, or None."""
    try:
        return await get_telegram_bot_url()
    except KeychainError:
        return None


def bot_at(config: ModelConfig, bot_url: str) -> Bot | None:
    """The bot that ``send`` writes with, for the other calls; ``None`` where it sends nothing."""
    dest = _destination(config, bot_url)
    if dest is None or not dest[0].endswith("/sendMessage"):
        return None
    address = dest[0].removesuffix("/sendMessage")
    return Bot(address, dest[1], config.notify.telegram.timeout_seconds)


async def call(bot: Bot, method: str, *, wait: float = 0.0, **params: Any) -> Any:
    """One call of the Bot API and its result. *wait*: how long Telegram may hold it."""
    url = f"{bot.address}/{method}"
    timeout = httpx.Timeout(bot.timeout, read=bot.timeout + wait)
    try:
        async with httpx.AsyncClient(timeout=timeout, transport=direct_transport(url)) as client:
            response = await client.post(url, json=params)
        body = response.json()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise BotError(0) from None
    if not isinstance(body, dict):
        raise BotError(0)
    if body.get("ok") is True:
        return body.get("result")
    asked = body.get("parameters")
    after = asked.get("retry_after") if isinstance(asked, dict) else None
    raise BotError(response.status_code, float(after) if isinstance(after, int) else 0.0)


async def _deliver(
    config: ModelConfig,
    message: str,
    bot_url: str | None,
) -> None:
    try:
        await send(config, message, bot_url=bot_url)
    except Exception:
        # Never include the exception text — it can carry the bot token.
        log.warning("telegram notify failed")


def schedule(
    config: ModelConfig,
    event: DaemonEvent,
    *,
    bot_url: str | None = None,
) -> asyncio.Task[None] | None:
    """Fire-and-forget Telegram delivery for an event ``alert_text`` has words for.

    Returns the task so a caller can keep it alive; ``None`` when this
    event is not a notify or Telegram is off.
    """
    if not config.notify.telegram.enabled:
        return None
    text = message_for(event)
    if text is None:
        return None
    return asyncio.create_task(_deliver(config, text, bot_url))
