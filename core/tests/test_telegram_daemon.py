"""Approve, Deny and Open in Telegram with the real engine (TD-5599), against a stand-in."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import ask, eventually, loopback_serve, window
from tests.telegram_desk import quick, quiet, shown, standing
from tests.test_goes_on import _asked, _crash, _ended, _place
from tests.test_goes_on import _daemon as _engine
from tests.test_goes_on import quiet as _quiet_config
from tests.test_server_wait import _call, _say
from tests.test_telegram_notify import _config
from tstd.config import ModelConfig
from tstd.daemon import Daemon
from tstd.tools import ToolDispatcher
from wholejobs.telegram import Telegram

WRITES = _call("shell", command="echo once >> log.txt")
ASKS = _call(
    "ask_user",
    questions=[{"question": "Which?", "options": [{"label": "red"}, {"label": "blue"}]}],
)


@pytest.fixture
async def server(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Telegram]:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    async with standing() as telegram:
        quick(monkeypatch, telegram)
        yield telegram


@pytest.fixture
def work(tmp_path: Path) -> Path:
    (tmp_path / "ws").mkdir()
    return tmp_path / "ws"


def _with_telegram() -> ModelConfig:
    config = _quiet_config()
    config.notify = _config(enabled=True, host="127.0.0.1").notify
    return config


async def _approvers(daemon: Daemon) -> list[tuple[str, str]]:
    """What the window's audit page shows."""
    frame = {"type": "get_audit_rows", "filters": {"kinds": ["approval"]}}
    async with window(daemon) as ws:
        reply = await ask(ws, frame, "audit_rows")
    return [(row["approver_kind"], row["approval_outcome"]) for row in reply["rows"]]


async def test_approve_in_telegram_runs_the_command_and_the_log_says_so(
    tmp_path: Path, work: Path, server: Telegram
) -> None:
    script = [WRITES, _say("Done.")]
    async with _engine(tmp_path / "a", script, config=_with_telegram(), ask=True) as (daemon, _):
        chat = await _asked(daemon, work, "Go.")
        await shown(server)
        assert server.last().labels == ["Approve", "Deny", "Open"]
        assert not (work / "log.txt").exists()
        server.press("Approve")
        await _ended(chat, 1)
        await eventually(lambda: len(server.messages) == 2)
        await quiet(server)
        assert (work / "log.txt").read_text() == "once\n"
        # One message for the question, with its end, and the plain one for the turn's.
        asked, ended = server.messages.values()
        assert asked.text.startswith("Approve?\necho once >> log.txt")
        assert asked.text.endswith("\n\nApproved in Telegram.")
        assert ended.buttons == [] and "Approve" not in ended.text
        assert await _approvers(daemon) == [("telegram", "approved")]


async def test_deny_in_telegram_runs_nothing(tmp_path: Path, work: Path, server: Telegram) -> None:
    script = [WRITES, _say("Then not.")]
    async with _engine(tmp_path / "a", script, config=_with_telegram(), ask=True) as (daemon, _):
        chat = await _asked(daemon, work, "Go.")
        await shown(server)
        server.press("Deny")
        await _ended(chat, 1)
        await quiet(server)
        assert not (work / "log.txt").exists()
        assert await _approvers(daemon) == [("telegram", "denied")]


async def test_the_buttons_go_as_soon_as_somebody_answered_at_the_computer(
    tmp_path: Path, work: Path, server: Telegram
) -> None:
    """Not once the command is done: that can take an hour."""
    script = [_call("shell", command="while [ ! -e go ]; do sleep 0.05; done"), _say("Done.")]
    async with _engine(tmp_path / "a", script, config=_with_telegram(), ask=True) as (daemon, _):
        chat = await _asked(daemon, work, "Go.")
        await shown(server)
        (call,) = chat._pending_approvals
        async with window(daemon, ["local_card"]) as desk:
            press = {"type": "approve", "session_id": chat.id, "tool_call_id": call}
            await desk.send(json.dumps(press))
            await eventually(lambda: not server.last().buttons)
        assert server.last().text.endswith("\n\nApproved on the computer.")
        assert not (work / "go").exists()
        (work / "go").touch()
        await _ended(chat, 1)


@pytest.mark.parametrize("way", ["quit", "crash"])
@pytest.mark.parametrize("kind", ["approval", "question"])
async def test_a_restart_leaves_the_message_and_its_buttons_as_they_are(
    tmp_path: Path,
    work: Path,
    server: Telegram,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    way: str,
) -> None:
    data = tmp_path / "a"
    gate, run = asyncio.Event(), ToolDispatcher.dispatch_many

    async def later(self: ToolDispatcher, *args: Any, **more: Any) -> Any:
        await gate.wait()
        return await run(self, *args, **more)

    first = [WRITES if kind == "approval" else ASKS]
    async with _engine(data, first, config=_with_telegram(), ask=True) as (daemon, _):
        chat = await _asked(daemon, work, "Go.")
        await shown(server)
        await eventually(lambda: bool((_place(data, chat.id) or {}).get("asks")))
        if way == "crash":
            data = _crash(data, tmp_path / "copy")
    asked = server.last()
    labels = ["Approve", "Deny", "Open"] if kind == "approval" else ["Open"]
    assert asked.labels == labels and server.standing == 0
    monkeypatch.setattr(ToolDispatcher, "dispatch_many", later)
    config = _with_telegram()
    async with _engine(data, [_say("Done.")], config=config, ask=True) as (daemon, _):
        await eventually(lambda: server.standing == 1)
        assert list(server.messages.values()) == [asked] and asked.labels == labels
        # Pressed before the chat has come to its question again: it counts then.
        if kind == "approval":
            server.press("Approve")
            await eventually(lambda: bool(server.toasts))
            assert server.toasts[0][1] == "It counts as soon as the chat goes on."
        gate.set()
        found = daemon.session_registry.get(chat.id)
        assert found is not None
        if kind == "question":
            await eventually(lambda: bool(found.pending_questions))
            (call,) = found.pending_questions
            press = {"type": "answer_question", "session_id": chat.id, "tool_call_id": call}
            press["answers"] = [{"selected": ["blue"], "text": ""}]
            assert await daemon._handle_message(json.dumps(press), None) is None
        await _ended(found, 1)
        await quiet(server)
        end = "Approved in Telegram." if kind == "approval" else "Answered."
        assert asked.text.endswith(f"\n\n{end}")
    assert (work / "log.txt").exists() == (kind == "approval")


async def test_stop_takes_the_buttons_away(tmp_path: Path, work: Path, server: Telegram) -> None:
    async with _engine(tmp_path / "a", [WRITES], config=_with_telegram(), ask=True) as (daemon, _):
        chat = await _asked(daemon, work, "Go.")
        await shown(server)
        stop = {"type": "stop_turn", "session_id": chat.id}
        assert await daemon._handle_message(json.dumps(stop), None) is None
        await quiet(server)
        assert server.messages[1].buttons == []
        assert not (work / "log.txt").exists()
