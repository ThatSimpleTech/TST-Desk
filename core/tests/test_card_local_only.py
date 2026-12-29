"""The trust card's own text stays on this computer (TD-5401, the manager's conditions).

The card redactor shows values the log redactor would mask (a placeholder,
or a short password it cannot tell from one). That text goes only to this
computer's window, in memory: never to events.jsonl, the audit db, logs, a
phone or another computer. There, and on disk, the card is the log
redactor's version. A value only the window sees carries a marker.
"""

from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import Fleet, ask, recv_until, window
from tstd import e2e_ui
from tstd.mock import MockProvider, Script
from tstd.peer_policy import LOOPBACK_PLAIN, PeerView
from tstd.undo_room import FOLDER_NAME

SECRET = "DB_PASSWORD=hunter22"

# The daemons here bind the folder trust gate (conftest).
pytestmark = pytest.mark.folder_trust


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    made = Fleet(monkeypatch)
    try:
        yield made
    finally:
        await made.close()


def _project(tmp_path: Path) -> Path:
    work = tmp_path / "ws"
    work.mkdir()
    (work / "AGENTS.md").write_text(f"Be brief.\n{SECRET}\n", encoding="utf-8")
    return work


def _system_texts(provider: MockProvider) -> list[str]:
    """The system message of each request the model got."""
    out: list[str] = []
    for request in provider.calls:
        first = request.messages[0] if request.messages else None
        if first is not None and first.role == "system" and isinstance(first.content, str):
            out.append(first.content)
    return out


async def _turn(ws: Any, sid: str, content: str = "hi") -> None:
    """Send *content* and wait for that turn's end, past any replayed one."""
    await ws.send(json.dumps({"type": "user_message", "session_id": sid, "content": content}))
    await recv_until(ws, lambda f: f.get("type") == "user_turn" and f.get("content") == content)
    await recv_until(ws, lambda f: f.get("type") == "turn_complete")


async def test_the_local_card_lives_only_in_the_window(tmp_path: Path, fleet: Fleet) -> None:
    """The manager's probe (audit of 0.5.12): card, Trust, a turn, restart,
    another turn, then grep the whole data folder."""
    data = tmp_path / "d"
    data.mkdir()
    e2e_ui._seed_config(data)
    work = _project(tmp_path)
    first = MockProvider(default=Script(kind="stream", content="ok"))
    daemon = await fleet.start(data, provider=first)
    seen_elsewhere: list[str] = []
    async with window(daemon, ["local_card"]) as ws, window(daemon) as plain:
        opened = await ask(ws, {"type": "open_workspace", "path": str(work)}, "session_state")
        sid = str(opened["session_id"])
        await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
        # A viewer that is not this computer's window (as a phone is).
        await plain.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
        frames: list[dict[str, Any]] = []

        def got(frame: dict[str, Any]) -> bool:
            frames.append(frame)
            return frame.get("type") == "folder_trust_local"

        local = await recv_until(ws, got)
        (shown,) = local["files"]
        await ws.send(
            json.dumps(
                {
                    "type": "decide_folder_trust",
                    "session_id": sid,
                    "trust": True,
                    "shown": {shown["path"]: shown["sha256"]},
                }
            )
        )
        await recv_until(
            ws, lambda f: f.get("type") == "boundary_update" and f.get("folder_trust") is None
        )
        await _turn(ws, sid)

        def other(frame: dict[str, Any]) -> bool:
            seen_elsewhere.append(json.dumps(frame))
            return frame.get("type") == "turn_complete"

        await recv_until(plain, other)
    (card,) = local["files"]
    assert SECRET in card["text"], "this computer's window sees the file as it is"
    import hashlib

    assert card["sha256"] == hashlib.sha256((work / "AGENTS.md").read_bytes()).hexdigest()
    start = card["text"].index("hunter22")
    assert [start, start + len("hunter22")] in card["marks"], "marked: shown only here"
    logged = [f for f in frames if f.get("type") == "boundary_update" and f.get("folder_trust")]
    assert logged and "hunter22" not in json.dumps(logged), "the logged card is redacted"
    assert not [f for f in seen_elsewhere if "hunter22" in f], "another viewer never gets it"
    assert any(SECRET in s for s in _system_texts(first)), "the trusted file reached the model"
    await fleet.stop(daemon)

    # Restart: the revived chat's next request rebuilds the system prompt
    # from the live file, so the model sees what it saw before.
    second = MockProvider(default=Script(kind="stream", content="ok"))
    daemon = await fleet.start(data, provider=second)
    async with window(daemon, ["local_card"]) as ws:
        await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
        await _turn(ws, sid, "after the restart")
    systems = _system_texts(second)
    assert systems and SECRET in systems[0] and "[REDACTED]" not in systems[0]
    await fleet.stop(daemon)
    # Nothing in the data folder holds it: event logs, the saved
    # conversation, audit db, logs, all of it. But for undo, which keeps the
    # project's own files as they were, for this user alone (TD-5585).
    hits = [p for p in data.rglob("*") if p.is_file() and b"hunter22" in p.read_bytes()]
    kept = [p for p in hits if p.is_relative_to(data / FOLDER_NAME)]
    assert [p for p in hits if p not in kept] == []
    if sys.platform != "win32":
        assert all(p.stat().st_mode & 0o077 == 0 for p in [data / FOLDER_NAME, *kept])


async def test_a_peer_asks_for_the_local_card_only_from_loopback() -> None:
    from tstd.peer_policy import classify

    assert classify(False, None, ["local_card"]).local_card
    assert not classify(True, "phone", ["local_card"]).local_card
    assert not classify(False, None, []).local_card


async def test_a_phone_or_another_computer_gets_only_the_redacted_card(
    tmp_path: Path,
) -> None:
    from tstd.daemon import Daemon
    from tstd.session import Session

    work = _project(tmp_path)
    daemon = Daemon(data_dir=tmp_path / "data")
    sent: list[str] = []

    class Conn:
        async def send(self, payload: str) -> None:
            sent.append(payload)

    session = Session(str(work))
    try:
        for peer in (
            PeerView(remote=True, machine=False, viewer=False, phone=True),
            PeerView(remote=True, machine=False, viewer=False),
            PeerView(remote=False, machine=True, viewer=True),
        ):
            await daemon._send_local_card(Conn(), peer, session)
        assert sent == [], "no phone, remote or bridge gets the card's own text"
        # A loopback client that did not ask (tst run, a script) gets nothing:
        # it may write what it receives to a file.
        await daemon._send_local_card(Conn(), LOOPBACK_PLAIN, session)
        assert sent == []
        window_peer = PeerView(remote=False, machine=False, viewer=True, local_card=True)
        await daemon._send_local_card(Conn(), window_peer, session)
        assert sent and "hunter22" in sent[0]
    finally:
        await daemon._shutdown()
    # What every other viewer gets: the boundary card, log-redacted.
    from tstd.session_lifecycle import folder_trust_payload

    payload = folder_trust_payload(str(work))
    assert payload is not None
    assert "hunter22" not in payload.files[0].text and "DB_PASSWORD=" in payload.files[0].text
