"""TD-5574: a note's card that was decided does not come back when the chat is opened.

Accepting or refusing took the proposal out of the engine's memory and wrote nothing
into the chat's log, which brings the card at every opening.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_memory_not_tool import _daemon, _open, _seed_turn
from tstd.daemon import Daemon
from tstd.protocol import MemoryProposal, MemoryProposalDecision


async def _proposed(tmp_path: Path) -> tuple[Daemon, str, str]:
    daemon = _daemon(tmp_path, tmp_path / "ws")
    sid = await _open(daemon, tmp_path / "ws")
    await _seed_turn(daemon, sid)
    await daemon._handle_message(json.dumps({"type": "end_session", "session_id": sid}), None)
    session = daemon.session_registry.get(sid)
    assert session is not None
    [proposal] = [e for e in session.event_log.all_events if isinstance(e, MemoryProposal)]
    return daemon, sid, proposal.proposal_id


def _decided(daemon: Daemon, sid: str) -> list[tuple[str, str]]:
    session = daemon.session_registry.get(sid)
    assert session is not None
    events = session.event_log.all_events
    return [(e.proposal_id, e.decision) for e in events if isinstance(e, MemoryProposalDecision)]


async def _close(daemon: Daemon, sid: str) -> None:
    runner = daemon.session_registry.get_runner(sid)
    if runner is not None:
        await runner.cancel()
    await daemon._shutdown()


@pytest.mark.parametrize(
    ("frame", "decision"),
    [
        ({"type": "memory_accept"}, "saved"),
        (
            {
                "type": "memory_edit",
                "files": [{"path": ".tst/memory/MEMORY.md", "content": "mine\n"}],
            },
            "edited",
        ),
        ({"type": "memory_reject"}, "dismissed"),
    ],
)
async def test_a_decided_note_is_closed_in_the_log(
    tmp_path: Path, frame: dict[str, Any], decision: str
) -> None:
    daemon, sid, note = await _proposed(tmp_path)
    message = json.dumps({**frame, "session_id": sid, "proposal_id": note})
    try:
        await daemon._handle_message(message, None)
        assert _decided(daemon, sid) == [(note, decision)]
        # A second click, from another window, changes nothing.
        reply = await daemon._handle_message(message, None)
        assert json.loads(str(reply))["code"] == "no_memory_proposal"
        assert _decided(daemon, sid) == [(note, decision)]
    finally:
        await _close(daemon, sid)


async def _propose_again(daemon: Daemon, sid: str) -> str:
    session = daemon.session_registry.get(sid)
    assert session is not None
    await _seed_turn(daemon, sid)
    await daemon._handle_message(json.dumps({"type": "end_session", "session_id": sid}), None)
    found = [e for e in session.event_log.all_events if isinstance(e, MemoryProposal)]
    return found[-1].proposal_id


@pytest.mark.parametrize("restarted", [False, True])
async def test_a_note_that_a_newer_one_replaced_is_closed_by_the_first_click(
    tmp_path: Path, restarted: bool
) -> None:
    """The newer one stays open meanwhile, also after a restart (TD-5581)."""
    daemon, sid, old = await _proposed(tmp_path)
    new = await _propose_again(daemon, sid)
    assert new != old
    if restarted:
        daemon._pending_memory.clear()  # it is only in the chat's log then
    try:
        for asked in (old, old, "never-proposed"):
            frame = {"type": "memory_accept", "session_id": sid, "proposal_id": asked}
            reply = await daemon._handle_message(json.dumps(frame), None)
            assert json.loads(str(reply))["code"] == "no_memory_proposal"
        assert _decided(daemon, sid) == [(old, "expired")]
        frame = {"type": "memory_accept", "session_id": sid, "proposal_id": new}
        reply = await daemon._handle_message(json.dumps(frame), None)
        assert json.loads(str(reply))["type"] == "memory_files"
        assert _decided(daemon, sid) == [(old, "expired"), (new, "saved")]
    finally:
        await _close(daemon, sid)
