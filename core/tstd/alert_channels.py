"""Which alert channels are on, and the email one (TD-5507).

The webhook channels post from their own ``notify`` modules. Email was
only ever a scheduled job's report, so a paused chat never reached someone
who had set up nothing else. Its alert goes to the mailbox it is sent
from: that is the owner's own, and the only address the config holds.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING

from .alert_text import message_for, waiting_text
from .connectors import google_flow, google_tokens, microsoft_flow, microsoft_tokens
from .keychain import (
    DISCORD_WEBHOOK_ACCOUNT,
    NTFY_TOPIC_ACCOUNT,
    SLACK_WEBHOOK_ACCOUNT,
    SMTP_PASSWORD_ACCOUNT,
    TELEGRAM_BOT_ACCOUNT,
    KeychainError,
)
from .logging import get_logger
from .notify.email import EmailNotifyError, is_address
from .notify.email import send as send_email
from .protocol import AlertChannel, DaemonEvent, TodoLoop, TurnComplete, UserTurn
from .protocol import SessionState as SessionStateEvent
from .todo_loop import REVIEW_ENDS
from .turn_seal import LOOP_CRASHED

if TYPE_CHECKING:
    from .config import ModelConfig

log = get_logger("tstd.alert_channels")


async def channels_on(config: ModelConfig) -> list[AlertChannel]:
    """The channels an alert would leave on now, in the order settings lists them.

    On means switched on, with a destination, with its secret stored. Only
    presence is asked of the keychain, and only for a channel that is
    switched on, so a computer with none never waits on a locked one.
    """
    notify = config.notify
    hooks: tuple[tuple[AlertChannel, bool, str, str], ...] = (
        ("slack", notify.slack.enabled, notify.slack.host, SLACK_WEBHOOK_ACCOUNT),
        ("ntfy", notify.ntfy.enabled, notify.ntfy.host, NTFY_TOPIC_ACCOUNT),
        ("discord", notify.discord.enabled, notify.discord.host, DISCORD_WEBHOOK_ACCOUNT),
        ("telegram", notify.telegram.enabled, notify.telegram.host, TELEGRAM_BOT_ACCOUNT),
    )
    on = [
        name
        for name, enabled, host, account in hooks
        if enabled and host.strip() and await _stored(account)
    ]
    if await _email_ready(config):
        on.append("email")
    return on


async def _stored(account: str) -> bool:
    # Through the module, so the suite's keychain isolation covers it.
    from . import keychain

    try:
        return await keychain.secret_is_stored(account)
    except (KeychainError, FileNotFoundError):
        return False


async def _email_ready(config: ModelConfig) -> bool:
    email = config.notify.email
    if not email.enabled:
        return False
    if email.method == "microsoft":
        microsoft = microsoft_tokens.KeychainTokenStore()
        return config.connectors.microsoft.enabled() and await microsoft.stored()
    if email.method == "google":
        google = google_tokens.KeychainTokenStore()
        return config.connectors.google.enabled() and await google.stored()
    return (
        bool(email.host.strip() and email.username.strip())
        and is_address(email.from_address)
        and await _stored(SMTP_PASSWORD_ACCOUNT)
    )


def rounds_used_up(event: DaemonEvent, log: Sequence[DaemonEvent]) -> bool:
    """Whether *event* ends a job that needs the person in the last round allowed."""
    if not isinstance(event, TurnComplete) or event.outcome != "needs_you":
        return False
    for logged in reversed(log):
        if isinstance(logged, TodoLoop) and logged.kind in REVIEW_ENDS:
            return logged.kind == "review_limit"
        if isinstance(logged, UserTurn) or (isinstance(logged, TurnComplete) and logged != event):
            return False
    return False


def schedule_email_alert(
    config: ModelConfig,
    event: DaemonEvent,
    *,
    unattended: bool,
    charter: bool = False,
    log: Sequence[DaemonEvent] = (),
    quiet_round_open: bool = False,
) -> asyncio.Task[None] | None:
    """Email a chat that waits on a person. ``None`` when *event* is no such thing.

    A pause is always mailed. An approval, a question or a plan is mailed
    only from unattended work: the person is sitting at any other chat, and
    a mailbox set up for job reports would fill with their own clicks. A
    finished job already mails its report, so an ended turn never does, with
    four exceptions. Nothing else says that a *charter* run's loop crashed. A
    chat whose review rounds are used up (its *log* says so) ends as "Needs
    you" where it paused before, and that pause was mailed (TD-5521). And so
    does one that needs the person after a round that changed no file, with
    its check failed or never run, and one that stopped twice with steps open and did
    nothing in between, which was a pause too (*quiet_round_open*).
    """
    if not config.notify.email.enabled:
        return None
    if charter and isinstance(event, TurnComplete) and event.error_code == LOOP_CRASHED:
        crashed = message_for(event) or LOOP_CRASHED
        return asyncio.create_task(send_email_alert(config, crashed), name="email-alert")
    needs_you = isinstance(event, TurnComplete) and event.outcome == "needs_you"
    if not unattended and needs_you and (quiet_round_open or rounds_used_up(event, log)):
        ended = message_for(event)
        if ended is None:
            return None
        return asyncio.create_task(send_email_alert(config, ended), name="email-alert")
    if not unattended and not isinstance(event, SessionStateEvent):
        return None
    text = waiting_text(event)
    if text is None:
        return None
    return asyncio.create_task(send_email_alert(config, text), name="email-alert")


async def send_email_alert(config: ModelConfig, message: str) -> None:
    """Mail *message* to the owner's own mailbox. Failures are logged, never raised."""
    if not config.notify.email.enabled:
        return
    label = message.partition(":")[0]
    try:
        await send_email(
            config,
            message,
            to=await _own_mailbox(config),
            subject=f"TST Desk: {label}",
            title=label,
        )
    except EmailNotifyError:
        return  # send() logged it
    except Exception as exc:
        # The text of any other error may quote the message or a token.
        log.warning("email alert failed", extra={"extra_fields": {"error": type(exc).__name__}})


async def _own_mailbox(config: ModelConfig) -> str:
    """The sending address, or the signed-in account's when none is typed."""
    email = config.notify.email
    if is_address(email.from_address):
        return email.from_address.strip()
    if email.method == "microsoft":
        microsoft = config.connectors.microsoft
        store = microsoft_tokens.KeychainTokenStore()
        token = await microsoft_tokens.ensure_access(microsoft, store)
        return await microsoft_flow.fetch_account(microsoft, token) or ""
    if email.method == "google":
        google = config.connectors.google
        token = await google_tokens.ensure_access(
            google, google_tokens.KeychainTokenStore(), google_tokens.KeychainSecretStore()
        )
        return await google_flow.fetch_account(google, token) or ""
    return ""
