"""An unanswered memory proposal writes nothing (TD-2404), and can be answered later (TD-5581).

Shutdown must not write. After a restart the card still works.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_memory_end import _daemon, _open, _seed_turn
from tstd.daemon import Daemon
from tstd.memory_store import memory_dir
from tstd.protocol import MemoryProposal


async def _close(daemon: Daemon, sid: str) -> None:
    runner = daemon.session_registry.get_runner(sid)
    if runner is not None:
        await runner.cancel()
    await daemon._shutdown()


class TestUnansweredProposal:
    async def test_shutdown_with_live_proposal_writes_nothing(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        daemon = _daemon(tmp_path, ws)
        sid = await _open(daemon, ws)
        await _seed_turn(daemon, sid)
        await daemon._handle_message(json.dumps({"type": "end_session", "session_id": sid}), None)
        session = daemon.session_registry.get(sid)
        assert session is not None
        assert any(isinstance(e, MemoryProposal) for e in session.event_log.all_events)
        assert sid in daemon._pending_memory
        await _close(daemon, sid)
        assert memory_dir(ws).joinpath("MEMORY.md").read_text(encoding="utf-8") == "old\n"

    async def test_shutdown_does_not_silently_accept(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        daemon = _daemon(tmp_path, ws)
        sid = await _open(daemon, ws)
        await _seed_turn(daemon, sid)
        await daemon._handle_message(json.dumps({"type": "end_session", "session_id": sid}), None)
        await _close(daemon, sid)
        assert memory_dir(ws).joinpath("MEMORY.md").read_text(encoding="utf-8") != "new\n"

    @pytest.mark.parametrize("answer", ["memory_accept", "memory_reject"])
    async def test_the_next_daemon_takes_the_answer(self, tmp_path: Path, answer: str) -> None:
        ws = tmp_path / "ws"
        first = _daemon(tmp_path, ws)
        sid = await _open(first, ws)
        await _seed_turn(first, sid)
        await first._handle_message(json.dumps({"type": "end_session", "session_id": sid}), None)
        session = first.session_registry.get(sid)
        assert session is not None
        proposal = next(e for e in session.event_log.all_events if isinstance(e, MemoryProposal))
        await _close(first, sid)

        message = {"type": answer, "session_id": sid, "proposal_id": proposal.proposal_id}
        for daemon_no in range(2):
            daemon = _daemon(tmp_path, tmp_path / "other")
            await daemon._restore_sessions()
            reply = await daemon._handle_message(json.dumps(message), None)
            await _close(daemon, sid)
            if daemon_no == 1:  # answered: also the one after knows
                assert reply is not None
                assert json.loads(reply)["code"] == "no_memory_proposal"
        text = memory_dir(ws).joinpath("MEMORY.md").read_text(encoding="utf-8")
        assert text == ("new\n" if answer == "memory_accept" else "old\n")
