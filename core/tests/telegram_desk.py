"""The keeper of the alerts in Telegram, against the stand-in for it, without an engine."""

from __future__ import annotations

import asyncio
import gc
import warnings
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import eventually
from tests.test_telegram_notify import _config
from tstd import telegram_alerts
from tstd.approval_record import Approver
from tstd.phone_alerts import PhoneAlerts
from tstd.protocol import (
    ApprovalRequest,
    DaemonEvent,
    PlanReview,
    Question,
    QuestionAnswered,
    QuestionOption,
    QuestionRequest,
)
from tstd.session import Session
from tstd.telegram_alerts import Moment, TelegramAlerts
from wholejobs.telegram import Telegram

COMPUTER = Approver("window")


class Desk:
    """One TST Desk: its chat, its alerts, and what it was told to answer."""

    def __init__(self, data: Path) -> None:
        data.mkdir(exist_ok=True)
        self.data = data
        self.config = _config(enabled=True, host="127.0.0.1")
        self.chat = Session(str(data))
        self.name: str | None = "Release 2.0"
        #: What the chat took: the call, and yes or no.
        self.took: list[tuple[str, bool]] = []
        #: What the chat says instead of taking an answer, and until when it takes its time.
        self.refuses: str | None = None
        self.gate = asyncio.Event()
        self.gate.set()
        #: How long this computer slept: only the wall's clock went on.
        self.slept = 0.0
        self.begin()

    def begin(self) -> None:
        """The engine starts: nothing is known but what is on the disk."""
        self.looked = asyncio.Event()
        self.telegram = TelegramAlerts(
            lambda: self.config,
            self.data,
            self._answer,
            lambda _: self.name,
            self.looked,
            self._now,
        )
        self.alerts = PhoneAlerts(
            self._deliver, lambda _: False, lambda _: self.name, elsewhere=self.telegram
        )
        self.telegram.start()

    async def again(self, *still: DaemonEvent, away: Any = None) -> None:
        """TST Desk ends and starts again; the chat goes on and still asks these."""
        await self.telegram.close()
        if away is not None:
            away()
        self.begin()
        for event in still:
            self.alerts.still_asks(self.chat, event)
        self.looked.set()

    def _now(self) -> Moment:
        wall, own = telegram_alerts.now()
        return wall + self.slept, own

    async def _deliver(self, frames: Any) -> int:
        return len(list(frames))

    async def _answer(self, session_id: str, tool_call_id: str, yes: bool) -> str | None:
        assert session_id == self.chat.id
        await self.gate.wait()
        if self.refuses is not None:
            return self.refuses
        self.took.append((tool_call_id, yes))
        self.answered(tool_call_id, yes, Approver("telegram"))
        return None

    def answered(self, call: str = "c1", yes: bool = True, by: Approver = COMPUTER) -> None:
        self.alerts.approval_over(self.chat.id, call, ("approved" if yes else "denied", by), False)

    def says(self, event: DaemonEvent) -> None:
        self.alerts.heard(self.chat, event, charter=False)

    def asks(self, command: str = "npm publish", call: str = "c1", **more: Any) -> ApprovalRequest:
        given: dict[str, Any] = {
            "tool_name": "shell",
            "arguments": {"command": command},
            "decision_class": "B",
            "summary": f"Run `{command}`",
            "reason": "decision class B requires approval",
            **more,
        }
        return ApprovalRequest(session_id=self.chat.id, tool_call_id=call, seq=1, **given)

    def wonders(self) -> QuestionRequest:
        options = [
            QuestionOption(label="main", description="What people have now"),
            QuestionOption(label="next"),
        ]
        asked = [
            Question(question="Which branch?", options=options),
            Question(question="And then?", options=options),
        ]
        return QuestionRequest(session_id=self.chat.id, tool_call_id="q1", questions=asked, seq=1)

    def plans(self, plan: str) -> PlanReview:
        return PlanReview(session_id=self.chat.id, tool_call_id="p1", plan=plan, seq=1)

    def chose(self) -> QuestionAnswered:
        return QuestionAnswered(
            session_id=self.chat.id, tool_call_id="q1", outcome="answered", answers=[], seq=1
        )


def quick(monkeypatch: pytest.MonkeyPatch, server: Telegram) -> None:
    """No waiting where a person would not see a difference, and the stand-in's address."""

    async def url() -> str:
        return server.url

    monkeypatch.setattr("tstd.notify.telegram.get_telegram_bot_url", url)
    monkeypatch.setattr(telegram_alerts, "POLL_SECONDS", 1.0)
    monkeypatch.setattr(telegram_alerts, "_MOST_SECONDS", 0.05)
    monkeypatch.setattr(telegram_alerts, "_TURN_SECONDS", 0.05)
    monkeypatch.setattr(telegram_alerts, "_ROOM_SECONDS", 0.2)
    monkeypatch.setattr(telegram_alerts, "_LEFT_SECONDS", 0.6)
    monkeypatch.setattr(telegram_alerts, "_TOAST_SECONDS", 0.2)


@asynccontextmanager
async def standing(chat: int | str = 4711) -> AsyncIterator[Telegram]:
    server = Telegram(chat=chat)
    await server.start()
    try:
        yield server
    finally:
        await server.stop()
        swept()


def swept() -> None:
    """A call that is taken back while it is being connected leaves its socket to the garbage
    collector (anyio does), which would say so in whatever test runs then."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ResourceWarning)
        gc.collect()


async def shown(server: Telegram, count: int = 1) -> None:
    """So many messages are in the chat, and TST Desk listens under them."""
    await eventually(lambda: len(server.messages) >= count and server.standing == 1)


async def quiet(server: Telegram) -> None:
    """No message has buttons, and nobody asks Telegram for anything any more."""
    await eventually(
        lambda: not any(m.buttons for m in server.messages.values()) and server.standing == 0
    )
    await asyncio.sleep(0.1)
    calls = len(server.calls)
    await asyncio.sleep(0.3)
    assert len(server.calls) == calls and server.waiting == 0
