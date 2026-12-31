"""A paused chat tells the person, once per channel (TD-5507).

The four webhook channels and email read one mapping. A pause a person
must lift is one alert that carries the reason; a Stop they clicked is
none. Whether the work gets on is no news to anybody outside: a pause for that
says that the chat waits, and not why. ``setup_state`` names the channels an
alert would go out on, so the window can say when there is none.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tstd import alert_channels
from tstd.alert_text import message_for
from tstd.config import (
    DiscordNotifyConfig,
    EmailNotifyConfig,
    ModelConfig,
    NotifyConfig,
    NtfyNotifyConfig,
    Preset,
    SlackNotifyConfig,
    TelegramNotifyConfig,
    TierConfig,
    cached_config,
)
from tstd.daemon import Daemon
from tstd.keychain import (
    DISCORD_WEBHOOK_ACCOUNT,
    NTFY_TOPIC_ACCOUNT,
    SLACK_WEBHOOK_ACCOUNT,
    SMTP_PASSWORD_ACCOUNT,
    TELEGRAM_BOT_ACCOUNT,
)
from tstd.notify import discord, ntfy, slack, telegram
from tstd.protocol import (
    ApprovalRequest,
    DaemonEvent,
    QuestionRequest,
    TodoLoop,
    TodoLoopKind,
    TurnCard,
    TurnComplete,
    TurnNeed,
    TurnOutcome,
    UserTurn,
)
from tstd.protocol import SessionState as SessionStateEvent
from tstd.session import Session
from tstd.turn_card import make_card
from tstd.turn_seal import LOOP_CRASHED

REASON = "spend cap exceeded ($2.01 of $2.00)"
WEBHOOKS = ("slack", "ntfy", "discord", "telegram")
Sent = list[tuple[str, str]]


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cached_config.cache_clear()


def _tier() -> TierConfig:
    return TierConfig(
        slug="t",
        base_url="http://127.0.0.1:11434/v1",
        input_price=0,
        output_price=0,
        cache_read_price=0,
        context_window=8192,
        max_output_tokens=256,
    )


def _config(*on: str) -> ModelConfig:
    def hook(name: str) -> dict[str, Any]:
        return {"enabled": name in on, "host": "127.0.0.1", "timeout_seconds": 1}

    return ModelConfig(
        presets={"t": Preset(brain=_tier(), worker=_tier(), validator=_tier())},
        active_preset="t",
        notify=NotifyConfig(
            slack=SlackNotifyConfig(**hook("slack")),
            ntfy=NtfyNotifyConfig(**hook("ntfy")),
            discord=DiscordNotifyConfig(**hook("discord")),
            telegram=TelegramNotifyConfig(**hook("telegram")),
            email=EmailNotifyConfig(
                enabled="email" in on,
                host="smtp.example.com",
                username="desk",
                from_address="owner@example.com",
            ),
        ),
    )


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Sent:
    """Every alert handed to a channel, as ``(channel, text)``."""
    out: Sent = []

    def fake(name: str) -> Callable[..., Any]:
        async def send(config: ModelConfig, message: str, **kwargs: object) -> None:
            if name == "email":
                assert kwargs["to"] == "owner@example.com"
            if getattr(config.notify, name).enabled:
                out.append((name, message))

        return send

    for name in WEBHOOKS:
        monkeypatch.setattr(f"tstd.notify.{name}.send", fake(name))
    monkeypatch.setattr("tstd.alert_channels.send_email", fake("email"))
    return out


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The keychain accounts that exist."""
    accounts: set[str] = set()

    async def is_stored(account: str) -> bool:
        return account in accounts

    monkeypatch.setattr("tstd.keychain.secret_is_stored", is_stored)
    return accounts


async def _open(tmp_path: Path, *on: str) -> tuple[Daemon, Session]:
    daemon = Daemon(data_dir=tmp_path / "data")
    daemon.config = _config(*on)
    raw = json.dumps({"type": "open_workspace", "path": str(tmp_path)})
    response = await daemon._handle_message(raw, None)
    assert response is not None
    session = daemon.session_registry.get(json.loads(response)["session_id"])
    assert session is not None
    return daemon, session


async def _settle() -> None:
    """Let the alert tasks run. The fakes never wait, so a few turns are enough."""
    for _ in range(10):
        await asyncio.sleep(0)


async def _close(daemon: Daemon, session: Session) -> None:
    runner = daemon.session_registry.get_runner(session.id)
    if runner is not None:
        await runner.cancel()
    await daemon._shutdown()


async def test_a_pause_sends_one_alert_on_every_channel(tmp_path: Path, sent: Sent) -> None:
    daemon, session = await _open(tmp_path, *WEBHOOKS, "email")
    await session.pause_at_cap(REASON)
    await _settle()
    assert sorted(name for name, _ in sent) == sorted([*WEBHOOKS, "email"])
    assert {text for _, text in sent} == {f"Paused: {REASON}"}

    # Resuming is the person's own doing. A second pause is a new alert.
    await session.resume()
    await _settle()
    assert len(sent) == 5
    sent.clear()
    await session.pause_at_cap("progress guard: the same tool call repeated 6 times", stuck=True)
    await _settle()
    assert sorted(name for name, _ in sent) == sorted([*WEBHOOKS, "email"])
    assert {text for _, text in sent} == {"Paused: The chat is waiting for you"}
    await _close(daemon, session)


async def test_a_stop_the_person_clicked_sends_nothing(tmp_path: Path, sent: Sent) -> None:
    daemon, session = await _open(tmp_path, *WEBHOOKS, "email")
    await session.pause_at_cap(REASON)
    await _settle()
    sent.clear()
    await session.stop_turn()
    await session.event_log.add(
        TurnComplete(
            session_id=session.id,
            tokens=1,
            cost=0,
            tier="worker",
            duration=0.1,
            error_code="stopped",
            seq=1,
        )
    )
    await _settle()
    assert sent == []
    await _close(daemon, session)


def _question(session_id: str) -> QuestionRequest:
    return QuestionRequest(
        session_id=session_id,
        tool_call_id="tc-q",
        questions=[
            {  # type: ignore[list-item]
                "header": "Branch",
                "question": "Which branch should I use?",
                "options": [
                    {"label": "main", "description": ""},
                    {"label": "dev", "description": ""},
                ],
            }
        ],
        seq=1,
    )


async def test_a_waiting_unattended_chat_sends_its_question_by_email(
    tmp_path: Path, sent: Sent
) -> None:
    """LEAD-06. A chat someone is sitting at does not mail each question."""
    daemon, session = await _open(tmp_path, "email")
    await session.event_log.add(_question(session.id))
    await _settle()
    assert sent == []

    session.scheduled_run = True
    await session.event_log.add(_question(session.id))
    await _settle()
    assert len(sent) == 1
    assert "Which branch should I use?" in sent[0][1]
    await _close(daemon, session)


async def test_an_unattended_run_that_stops_is_mailed_too(tmp_path: Path, sent: Sent) -> None:
    daemon, session = await _open(tmp_path, "email")
    await daemon._notify_unattended_stop("Autonomy stopped: spend cap exceeded\n\nBranch: x")
    assert sent == [("email", "Autonomy stopped: spend cap exceeded\n\nBranch: x")]
    await _close(daemon, session)


async def test_a_charter_run_that_crashes_is_mailed(tmp_path: Path, sent: Sent) -> None:
    """Nobody is there to see it, and it writes no report. A job does."""
    daemon, session = await _open(tmp_path, "email")
    crash = TurnComplete(
        session_id=session.id,
        tokens=0,
        cost=0,
        tier="worker",
        duration=0.1,
        failed=True,
        error_code=LOOP_CRASHED,
        seq=1,
    )
    await session.event_log.add(crash)
    session.scheduled_run = True
    await session.event_log.add(crash)
    await _settle()
    assert sent == []

    session.scheduled_run, session.autonomy = False, True
    await session.event_log.add(crash)
    await _settle()
    assert sent == [("email", f"Turn failed: {LOOP_CRASHED}")]
    await _close(daemon, session)


async def test_ten_rounds_of_an_unattended_run_ring_for_the_one_that_failed(
    tmp_path: Path, sent: Sent
) -> None:
    """TD-5599: each round ends a turn, and nine alerts of ten said only that it goes on."""
    daemon, session = await _open(tmp_path, *WEBHOOKS)
    session.autonomy = True
    for number in range(10):
        failed = number == 4
        await session.event_log.add(
            TurnComplete(
                session_id=session.id,
                tokens=1,
                cost=0,
                tier="worker",
                duration=0.1,
                failed=failed,
                error_code="model_error" if failed else None,
                seq=1,
            )
        )
    await _settle()
    assert sorted(sent) == sorted((name, "Turn failed: model_error") for name in WEBHOOKS)
    # The run tells its own end, once.
    sent.clear()
    await daemon._notify_unattended_stop("Autonomy complete: definition of done met")
    assert len(sent) == len(WEBHOOKS)
    await _close(daemon, session)


def _loop(session: Session, kind: TodoLoopKind) -> TodoLoop:
    return TodoLoop(session_id=session.id, kind=kind, round=5, round_limit=5, seq=1)


def _ended(session: Session, outcome: TurnOutcome) -> TurnComplete:
    needs = [TurnNeed(kind="unsettled", text="npm test", reason="exited with code 1")]
    return TurnComplete(
        session_id=session.id,
        tokens=1,
        cost=0,
        tier="worker",
        duration=0.1,
        outcome=outcome,
        needs=needs if outcome != "checked" else [],
        card=make_card(outcome, needs if outcome != "checked" else [], []),
        seq=1,
    )


async def test_a_chat_that_used_up_its_rounds_is_mailed_when_it_needs_the_person(
    tmp_path: Path, sent: Sent
) -> None:
    """TD-5521: it paused there before, and a pause is mailed."""
    daemon, session = await _open(tmp_path, "email")
    await session.event_log.add(_loop(session, "review_started"))
    await session.event_log.add(_loop(session, "review_limit"))
    await session.event_log.add(_ended(session, "needs_you"))
    await _settle()
    text = "Not finished: A test still fails, so it may not work."
    assert sent == [("email", text)]
    await _close(daemon, session)


async def test_an_end_that_a_command_goes_on_from_is_told_when_the_woken_turn_ends(
    tmp_path: Path, sent: Sent
) -> None:
    """TD-5602: on every channel, also by mail once the rounds are used up."""
    daemon, session = await _open(tmp_path, *WEBHOOKS, "email")
    card = TurnCard(state="waiting", line="The build is running.", wakes=True)
    waits = _ended(session, "needs_you").model_copy(update={"card": card})
    await session.event_log.add(_loop(session, "review_limit"))
    await session.event_log.add(waits)
    await _settle()
    assert sent == []

    await session.event_log.add(
        UserTurn(session_id=session.id, turn_id="t2", content="It ended.", from_app=True, seq=1)
    )
    await session.event_log.add(_loop(session, "review_limit"))
    alone = card.model_copy(update={"wakes": False})
    await session.event_log.add(waits.model_copy(update={"card": alone}))
    await _settle()
    assert sorted(name for name, _ in sent) == sorted([*WEBHOOKS, "email"])
    assert {text for _, text in sent} == {"Waiting: The build is running."}
    await _close(daemon, session)


@pytest.mark.parametrize(
    ("kind", "outcome"),
    [
        ("review_limit", "checked"),
        ("review_limit", "unchecked"),
        ("review_failed", "needs_you"),
        ("review_clean", "needs_you"),
    ],
)
async def test_every_other_ending_of_a_chat_is_not_mailed(
    tmp_path: Path, sent: Sent, kind: TodoLoopKind, outcome: TurnOutcome
) -> None:
    """The one after a round that changed nothing is in ``test_quiet_round_mail.py``."""
    daemon, session = await _open(tmp_path, "email")
    await session.event_log.add(_loop(session, kind))
    await session.event_log.add(_ended(session, outcome))
    await _settle()
    assert sent == []
    await _close(daemon, session)


async def test_rounds_used_up_in_an_earlier_turn_mail_nothing_now(
    tmp_path: Path, sent: Sent
) -> None:
    daemon, session = await _open(tmp_path, "email")
    await session.event_log.add(_loop(session, "review_limit"))
    await session.event_log.add(_ended(session, "checked"))
    await session.event_log.add(_ended(session, "needs_you"))
    await _settle()
    assert sent == []
    await _close(daemon, session)


async def test_a_scheduled_job_that_used_up_its_rounds_mails_its_report_only(
    tmp_path: Path, sent: Sent
) -> None:
    daemon, session = await _open(tmp_path, "email")
    session.scheduled_run = True
    await session.event_log.add(_loop(session, "review_limit"))
    await session.event_log.add(_ended(session, "needs_you"))
    await _settle()
    assert sent == []
    await _close(daemon, session)


async def test_email_failure_never_reaches_the_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd.notify.email import EmailNotifyError

    async def refuse(config: ModelConfig, message: str, **kwargs: object) -> None:
        raise EmailNotifyError("SMTPException", "server said no")

    monkeypatch.setattr("tstd.alert_channels.send_email", refuse)
    await alert_channels.send_email_alert(_config("email"), "Paused: x")


@pytest.mark.parametrize("method", ["microsoft", "google"])
async def test_a_blank_address_means_the_signed_in_mailbox(
    monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    """Both sign-ins send with no address typed, so an alert has to find one."""
    config = _config("email")
    config.notify.email.method = method  # type: ignore[assignment]
    to: list[object] = []

    async def capture(config: ModelConfig, message: str, **kwargs: object) -> None:
        to.append(kwargs["to"])

    async def access(*args: object) -> str:
        return "token"

    async def account(connector: object, token: str) -> str:
        return "me@example.com"

    monkeypatch.setattr("tstd.alert_channels.send_email", capture)
    monkeypatch.setattr(f"tstd.alert_channels.{method}_tokens.ensure_access", access)
    monkeypatch.setattr(f"tstd.alert_channels.{method}_flow.fetch_account", account)
    await alert_channels.send_email_alert(config, "Paused: x")
    config.notify.email.from_address = ""
    await alert_channels.send_email_alert(config, "Paused: x")
    assert to == ["owner@example.com", "me@example.com"]


def _state(state: str, reason: str | None) -> DaemonEvent:
    return SessionStateEvent(session_id="s1", state=state, reason=reason, seq=1)  # type: ignore[arg-type]


def test_one_mapping_for_every_channel() -> None:
    for module in (slack, ntfy, discord, telegram):
        assert module.message_for is message_for
    assert message_for(_state("paused", REASON)) == f"Paused: {REASON}"
    assert message_for(_state("paused", None)) == "Paused: The chat is waiting for you"
    for state in ("running", "cancelled", "complete", "failed", "awaiting_approval"):
        assert message_for(_state(state, "x")) is None
    approval = ApprovalRequest(
        session_id="s1",
        tool_call_id="tc-1",
        tool_name="shell",
        arguments={},
        decision_class="B",
        summary="Run `echo hi`",
        reason="r",
        seq=1,
    )
    assert message_for(approval) == "Approval needed: Run `echo hi`"


class TestChannelsOn:
    async def test_none_by_default(self) -> None:
        assert await alert_channels.channels_on(_config()) == []

    async def test_a_channel_is_on_only_when_an_alert_would_leave(self, stored: set[str]) -> None:
        everything = _config(*WEBHOOKS, "email")
        assert await alert_channels.channels_on(everything) == []
        stored |= {
            SLACK_WEBHOOK_ACCOUNT,
            NTFY_TOPIC_ACCOUNT,
            DISCORD_WEBHOOK_ACCOUNT,
            TELEGRAM_BOT_ACCOUNT,
            SMTP_PASSWORD_ACCOUNT,
        }
        assert await alert_channels.channels_on(everything) == [*WEBHOOKS, "email"]
        assert await alert_channels.channels_on(_config("ntfy")) == ["ntfy"]
        no_host = _config("ntfy")
        no_host.notify.ntfy.host = ""
        assert await alert_channels.channels_on(no_host) == []
        no_sender = _config("email")
        no_sender.notify.email.from_address = ""
        assert await alert_channels.channels_on(no_sender) == []

    async def test_setup_state_names_the_channels(self, tmp_path: Path, stored: set[str]) -> None:
        daemon, session = await _open(tmp_path, "ntfy")
        raw = json.dumps({"type": "get_setup_state"})
        reply = await daemon._handle_message(raw, None)
        assert reply is not None
        assert json.loads(reply)["alert_channels"] == []
        stored.add(NTFY_TOPIC_ACCOUNT)
        reply = await daemon._handle_message(raw, None)
        assert reply is not None
        assert json.loads(reply)["alert_channels"] == ["ntfy"]
        await _close(daemon, session)
