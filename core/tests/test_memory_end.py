"""End session and a quiet chat run distill (TD-2302); a quit asks for nothing (TD-5581)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest

from tests.test_loop import make_config
from tests.test_usage_recording import ScriptedProvider
from tstd.daemon import Daemon
from tstd.memory_store import memory_dir
from tstd.mock import MockProvider, Script
from tstd.protocol import MemoryProposal, TurnComplete
from tstd.provider import ChatCompletionRequest, ChatMessage, ProviderError, StreamChunk


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _script(payload: object) -> Script:
    return Script(kind="text", content=json.dumps(payload))


async def _open(daemon: Daemon, workspace: Path) -> str:
    reply = await daemon._handle_message(
        json.dumps({"type": "open_workspace", "path": str(workspace)}),
        None,
    )
    assert reply is not None
    return str(json.loads(reply)["session_id"])


async def _seed_turn(daemon: Daemon, session_id: str) -> None:
    session = daemon.session_registry.get(session_id)
    assert session is not None
    session.conversation.extend(
        [
            ChatMessage(role="user", content="pin ruff"),
            ChatMessage(role="assistant", content="done"),
        ]
    )
    await session.event_log.add(
        TurnComplete(
            session_id=session_id,
            tokens=10,
            cost=0.0,
            tier="brain",
            duration=0.1,
            seq=1,
        )
    )


def _daemon(tmp_path: Path, workspace: Path) -> Daemon:
    _write(memory_dir(workspace) / "MEMORY.md", "old\n")
    mock = MockProvider(
        scripts={
            "test-worker": _script(
                {"changes": [{"action": "replace", "path": "MEMORY.md", "content": "new\n"}]}
            )
        }
    )
    daemon = Daemon(data_dir=tmp_path / "data", provider=mock)
    daemon.config = make_config()
    return daemon


class TestEndSession:
    async def test_end_session_emits_proposal_and_does_not_write(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        daemon = _daemon(tmp_path, ws)
        sid = await _open(daemon, ws)
        await _seed_turn(daemon, sid)
        reply = await daemon._handle_message(
            json.dumps({"type": "end_session", "session_id": sid}),
            None,
        )
        assert reply is None
        session = daemon.session_registry.get(sid)
        assert session is not None
        proposals = [e for e in session.event_log.all_events if isinstance(e, MemoryProposal)]
        assert len(proposals) == 1
        assert proposals[0].files[0].after == "new\n"
        assert memory_dir(ws).joinpath("MEMORY.md").read_text(encoding="utf-8") == "old\n"
        runner = daemon.session_registry.get_runner(sid)
        if runner is not None:
            await runner.cancel()
        await daemon._shutdown()

    async def test_end_session_skips_when_no_turn(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        daemon = _daemon(tmp_path, ws)
        sid = await _open(daemon, ws)
        await daemon._handle_message(json.dumps({"type": "end_session", "session_id": sid}), None)
        session = daemon.session_registry.get(sid)
        assert session is not None
        assert [e for e in session.event_log.all_events if isinstance(e, MemoryProposal)] == []
        runner = daemon.session_registry.get_runner(sid)
        if runner is not None:
            await runner.cancel()
        await daemon._shutdown()


def _proposals(daemon: Daemon, sid: str) -> list[MemoryProposal]:
    session = daemon.session_registry.get(sid)
    assert session is not None
    return [e for e in session.event_log.all_events if isinstance(e, MemoryProposal)]


async def _until(done: Callable[[], object]) -> None:
    for _ in range(500):
        if done():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it did not come")


class TestQuietChat:
    async def test_a_quit_asks_no_model(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        daemon = _daemon(tmp_path, ws)
        sid = await _open(daemon, ws)
        await _seed_turn(daemon, sid)
        await daemon._shutdown()
        assert _proposals(daemon, sid) == []
        provider = daemon._provider
        assert isinstance(provider, MockProvider) and provider.calls == []

    async def test_a_quiet_chat_gets_its_proposal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("tstd.daemon.MEMORY_QUIET_SECONDS", 0.05)
        ws = tmp_path / "ws"
        daemon = _daemon(tmp_path, ws)
        sid = await _open(daemon, ws)
        await _seed_turn(daemon, sid)
        await _until(lambda: _proposals(daemon, sid))
        assert memory_dir(ws).joinpath("MEMORY.md").read_text(encoding="utf-8") == "old\n"
        await asyncio.sleep(0.2)  # nothing new in the chat: nothing is asked again
        assert len(_proposals(daemon, sid)) == 1
        await daemon._shutdown()

    async def test_a_new_turn_starts_the_wait_anew(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("tstd.daemon.MEMORY_QUIET_SECONDS", 60)
        ws = tmp_path / "ws"
        daemon = _daemon(tmp_path, ws)
        sid = await _open(daemon, ws)
        await _seed_turn(daemon, sid)
        first = daemon._quiet_chats[sid]
        await _seed_turn(daemon, sid)
        assert first.cancelled() and not daemon._quiet_chats[sid].cancelled()
        session = daemon.session_registry.get(sid)
        assert session is not None
        # A scheduled job's turn: nobody is there to be offered notes.
        daemon._quiet_chats.clear()
        session.scheduled_run = True
        await _seed_turn(daemon, sid)
        assert daemon._quiet_chats == {}
        await daemon._shutdown()

    async def test_a_summary_still_open_at_a_quit_is_dropped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A provider read may sit for minutes; it used to burn the shutdown budget (TD-4844)."""
        monkeypatch.setattr("tstd.daemon.MEMORY_QUIET_SECONDS", 0.0)
        asked = asyncio.Event()
        closed = asyncio.Event()

        class _Hang(MockProvider):
            async def chat_completion_stream(
                self, request: ChatCompletionRequest
            ) -> AsyncIterator[StreamChunk | ProviderError]:
                del request
                asked.set()
                try:
                    await asyncio.Event().wait()
                    yield ProviderError(code="unused", message="unused", retryable=False)
                finally:
                    closed.set()

        ws = tmp_path / "ws"
        _write(memory_dir(ws) / "MEMORY.md", "old\n")
        daemon = Daemon(data_dir=tmp_path / "data", provider=_Hang())
        daemon.config = make_config()
        sid = await _open(daemon, ws)
        await _seed_turn(daemon, sid)
        await asyncio.wait_for(asked.wait(), 5)
        await asyncio.wait_for(daemon._shutdown(), 5)
        assert closed.is_set()  # which hangs up on the server
        assert _proposals(daemon, sid) == []

    async def test_a_provider_that_cannot_distill_is_no_crash(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        _write(memory_dir(ws) / "MEMORY.md", "old\n")
        daemon = Daemon(data_dir=tmp_path / "data", provider=ScriptedProvider())
        daemon.config = make_config()
        sid = await _open(daemon, ws)
        await _seed_turn(daemon, sid)
        session = daemon.session_registry.get(sid)
        assert session is not None
        await daemon._run_distill(session)
        assert _proposals(daemon, sid) == []
        await daemon._shutdown()
