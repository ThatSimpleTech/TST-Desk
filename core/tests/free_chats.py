"""A chat whose model does the one thing it is told, for the tests of TD-5586."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import ClientConnection

from tests.machine_helpers import (
    ask,
    eventually,
    is_phone,
    loopback_serve,
    recv_until,
    tailscale_interfaces,
    window,
)
from tests.test_dispatch import make_config
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.protocol import ApprovalRequest, ChatPermissionsChanged, TurnComplete
from tstd.provider import ChatCompletionRequest, StreamChunk
from tstd.session import Session


class Obeys(MockProvider):
    """Runs the command that a message says after "run ", then says "Done."."""

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk]:
        last = request.messages[-1]
        said = last.content if isinstance(last.content, str) else ""
        command = said.partition("run ")[2].partition("\n")[0].strip()
        if last.role == "user" and command:
            call = json.dumps({"command": command})
            script = Script(kind="tool_call", tool_name="shell", tool_arguments=call)
        else:
            script = Script(kind="text", content="Done.")
        self._default = script
        async for chunk in super().chat_completion_stream(request):
            yield chunk


class Desk:
    """A daemon with one window, and what the tests ask of both."""

    def __init__(self, daemon: Daemon, ws: ClientConnection) -> None:
        self.daemon = daemon
        self.ws = ws

    async def chat(self, folder: Path) -> Session:
        # Not the state of a chat that was there before.
        before = {s.id for s in self.daemon.session_registry.all_sessions()}
        await self.ws.send(json.dumps({"type": "open_workspace", "path": str(folder)}))
        opened = await recv_until(
            self.ws, lambda f: f["type"] == "session_state" and f["session_id"] not in before
        )
        return self.session(opened["session_id"])

    async def reopen(self, session_id: str) -> Session:
        """After a restart: a chat comes back when a window shows it."""
        await ask(
            self.ws, {"type": "attach", "session_id": session_id, "from_seq": 1}, "replay_done"
        )
        return self.session(session_id)

    def session(self, session_id: str) -> Session:
        found = self.daemon.session_registry.get(session_id)
        assert found is not None
        return found

    async def set(self, session: Session, permissions: str) -> dict[str, Any]:
        """Choose, and what came back: the event, or the error."""
        await self.reopen(session.id)
        frame = {"type": "set_permissions", "session_id": session.id, "permissions": permissions}
        return await ask(self.ws, frame, "chat_permissions")


@pytest.fixture
def lines(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real sockets on 127.0.0.1 only."""
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())


@asynccontextmanager
async def desk(data: Path, model: MockProvider | None = None) -> AsyncIterator[Desk]:
    """A daemon on *data*; one after another on the same folder is a restart."""
    model = model if model is not None else Obeys()
    daemon = Daemon(data_dir=data, provider=model, interfaces=tailscale_interfaces)
    daemon.ws_server._is_remote_connection = is_phone
    daemon.config = make_config()
    task = asyncio.create_task(daemon.run())
    try:
        await asyncio.wait_for(daemon._restore_done.wait(), 30)
        async with window(daemon, ["machines", "local_card", "replay_done"]) as ws:
            yield Desk(daemon, ws)
            # A window that stopped reading would hold the close up for ten seconds.
            reading = asyncio.create_task(_read_out(ws))
        await reading
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


async def _read_out(ws: ClientConnection) -> None:
    async for _ in ws:
        pass


def cards(session: Session) -> list[ApprovalRequest]:
    return [e for e in session.event_log.all_events if isinstance(e, ApprovalRequest)]


def said(session: Session) -> list[str]:
    """Every choice this chat's log tells a window."""
    events = session.event_log.all_events
    return [e.permissions for e in events if isinstance(e, ChatPermissionsChanged)]


async def ended(session: Session, turns: int = 1) -> None:
    await eventually(
        lambda: sum(isinstance(e, TurnComplete) for e in session.event_log.all_events) >= turns,
        within=20,
    )


async def parked(session: Session) -> None:
    await eventually(lambda: session.state == "awaiting_approval", within=20)
