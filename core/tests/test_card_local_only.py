"""The trust card's own text stays on this computer (TD-5401, the manager's conditions).

The card redactor shows values the log redactor would mask (a placeholder,
or a short password it cannot tell from one). That text goes only to this
computer's window, in memory: never to events.jsonl, the audit db, logs, a
phone or another computer. There, and on disk, the card is the log
redactor's version. A value only the window sees carries a marker.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import Fleet, ask, recv_until, window
from tstd import e2e_ui
from tstd.mock import MockProvider, Script
from tstd.peer_policy import LOOPBACK_PLAIN, PeerView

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


async def test_the_local_card_lives_only_in_the_window(tmp_path: Path, fleet: Fleet) -> None:
    data = tmp_path / "d"
    data.mkdir()
    e2e_ui._seed_config(data)
    work = _project(tmp_path)
    daemon = await fleet.start(
        data, provider=MockProvider(default=Script(kind="stream", content="ok"))
    )
    async with window(daemon, ["local_card"]) as ws:
        opened = await ask(ws, {"type": "open_workspace", "path": str(work)}, "session_state")
        sid = str(opened["session_id"])
        await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
        frames: list[dict[str, Any]] = []

        def got(frame: dict[str, Any]) -> bool:
            frames.append(frame)
            return frame.get("type") == "folder_trust_local"

        local = await recv_until(ws, got)
        # Audit of 0.5.12: trust it from this window and run a turn, then
        # look for the value everywhere the daemon writes.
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
        await ws.send(json.dumps({"type": "user_message", "session_id": sid, "content": "hi"}))
        await recv_until(ws, lambda f: f.get("type") == "turn_complete")
    (card,) = local["files"]
    assert SECRET in card["text"], "this computer's window sees the file as it is"
    import hashlib

    assert card["sha256"] == hashlib.sha256((work / "AGENTS.md").read_bytes()).hexdigest()
    start = card["text"].index("hunter22")
    assert [start, start + len("hunter22")] in card["marks"], "marked: shown only here"
    logged = [f for f in frames if f.get("type") == "boundary_update" and f.get("folder_trust")]
    assert logged and "hunter22" not in json.dumps(logged), "the logged card is redacted"
    await fleet.stop(daemon)
    # Nothing in the data folder holds it: event logs, audit db, logs, all of it.
    hits = [p for p in data.rglob("*") if p.is_file() and b"hunter22" in p.read_bytes()]
    assert hits == []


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
