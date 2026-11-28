"""CHAT-02: a user_turn names the typed text and the files apart from the folded copy."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path

import pytest

from tests.test_session_lifecycle import _connect_and_handshake, _open_workspace, _RunningDaemon
from tests.test_session_title import _send_user_message
from tstd.protocol import TurnAttachment, UserTurn
from tstd.queued_messages import messages_from_rows, queue_rows
from tstd.session import QueuedUserMessage


@pytest.mark.asyncio
async def test_a_text_file_send_logs_typed_text_and_a_chip(tmp_path: Path) -> None:
    body = base64.b64encode(b"abc\n").decode()
    async with _RunningDaemon() as daemon:
        ws = await _connect_and_handshake(
            f"ws://127.0.0.1:{daemon.ws_server.port}", daemon.ws_server.token
        )
        sid = (await _open_workspace(ws, str(tmp_path)))["session_id"]
        await _send_user_message(
            ws, sid, "message with a file", [{"name": "notes.txt", "content_b64": body}]
        )
        session = daemon.session_registry.get(sid)
        assert session is not None
        turn: UserTurn | None = None
        for _ in range(100):
            turns = [e for e in session.event_log.events_from(0) if isinstance(e, UserTurn)]
            if turns:
                turn = turns[0]
                break
            await asyncio.sleep(0.05)
        assert turn is not None
        assert turn.typed == "message with a file"
        assert turn.attachments is not None
        assert [(a.name, a.size) for a in turn.attachments] == [("notes.txt", 4)]
        # The model's copy still has the file's text in it.
        assert "abc" in turn.content
        await ws.close()


def test_a_held_message_keeps_its_typed_text_and_chips() -> None:
    held = QueuedUserMessage(
        display="hi\n\n--- attached file ---",
        provider="hi\n\n--- attached file ---",
        typed="hi",
        attachments=[TurnAttachment(name="a.txt", size=2)],
    )
    back = messages_from_rows(queue_rows([held]))
    assert back[0].typed == "hi"
    assert back[0].attachments == [TurnAttachment(name="a.txt", size=2)]


def test_a_plain_send_has_neither() -> None:
    back = messages_from_rows(queue_rows([QueuedUserMessage.plain("plain")]))
    assert back[0].typed is None
    assert back[0].attachments is None
