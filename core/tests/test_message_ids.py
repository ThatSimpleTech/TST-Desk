"""TD-5508: a message is confirmed once saved, and the same id never runs twice.

The window makes each message's id and sends it again after a reconnect when
no confirmation came. It cannot know whether the engine died before or after
saving, so the engine must know its own: live, after a restart, and after the
log that named the turn was trimmed. Real daemons on loopback and the mock
provider; a client that sends no id is served as before.
"""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import ClientConnection

from tests.machine_helpers import FakeKeychain, Fleet, ask, recv_until, window
from tests.test_queued_restart import SID, _restored, _row, _stop, paused_session, stuck_after
from tests.test_queued_restart import _same_read as same_read
from tests.test_two_daemons import VIEWER, _for, _open, _pair, _until
from tstd import attachments, data_version
from tstd.daemon import Daemon
from tstd.data_version import NewerData
from tstd.mock import MockProvider, Script
from tstd.protocol import TurnComplete, UserTurn
from tstd.session_persist import SessionPersist


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    made = Fleet(monkeypatch)
    try:
        yield made
    finally:
        await made.close()


def _says(text: str = "ok") -> MockProvider:
    return MockProvider(default=Script(kind="stream", content=text))


def _frame(sid: str, content: str, message_id: str | None, **more: Any) -> str:
    frame = {"type": "user_message", "session_id": sid, "content": content, **more}
    if message_id is not None:
        frame["message_id"] = message_id
    return json.dumps(frame)


def _is(kind: str) -> Any:
    return lambda f: f.get("type") == kind


async def _attached(ws: ClientConnection, sid: str) -> None:
    await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))


def _turns(daemon: Daemon, sid: str) -> list[str]:
    sess = daemon.session_registry.get(sid)
    assert sess is not None
    return [e.turn_id for e in sess.event_log.all_events if isinstance(e, UserTurn)]


async def test_the_same_id_twice_makes_one_turn(tmp_path: Path, fleet: Fleet) -> None:
    daemon = await fleet.start(tmp_path / "d", provider=_says())
    mid = str(uuid.uuid4())
    async with window(daemon) as ws:
        sid = await _open(ws, tmp_path / "ws")
        await _attached(ws, sid)
        got = await ask(ws, json.loads(_frame(sid, "hello", mid)), "user_message_accepted")
        assert (got["session_id"], got["message_id"], got["seq"]) == (sid, mid, 1)
        await recv_until(ws, _is("turn_complete"))
        # The confirmation was lost, so the window sends it again.
        again = await ask(ws, json.loads(_frame(sid, "hello", mid)), "user_message_accepted")
        assert again["message_id"] == mid
        # A new message with the same words is a new message.
        other = str(uuid.uuid4())
        await ws.send(_frame(sid, "hello", other))
        await recv_until(ws, _is("turn_complete"))
    assert _turns(daemon, sid) == [mid, other]


async def test_it_is_confirmed_only_once_it_is_saved(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = await fleet.start(tmp_path / "d", provider=_says())
    mid = str(uuid.uuid4())
    async with window(daemon) as ws:
        sid = await _open(ws, tmp_path / "ws")
        await _attached(ws, sid)
        real = daemon._session_persist.save_queue

        def full(session_id: str, entries: list[dict[str, Any]]) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(daemon._session_persist, "save_queue", full)
        refused = await ask(ws, json.loads(_frame(sid, "hello", mid)), "user_message_accepted")
        assert (refused["type"], refused["code"]) == ("error", "message_not_saved")
        monkeypatch.setattr(daemon._session_persist, "save_queue", real)
        # It was never accepted, so the same id sent again is not a duplicate.
        await ws.send(_frame(sid, "hello", mid))
        await recv_until(ws, _is("turn_complete"))
    assert _turns(daemon, sid) == [mid]


async def test_the_same_id_after_a_restart_makes_no_second_turn(
    tmp_path: Path, fleet: Fleet
) -> None:
    mid = str(uuid.uuid4())
    first = await fleet.start(tmp_path / "d", provider=_says())
    async with window(first) as ws:
        sid = await _open(ws, tmp_path / "ws")
        await _attached(ws, sid)
        await ws.send(_frame(sid, "hello", mid))
        await recv_until(ws, _is("turn_complete"))
    await fleet.stop(first)

    # A long chat's log window drops the oldest events, this turn among them.
    events = tmp_path / "d" / "sessions" / sid / "events.jsonl"
    lines = (await asyncio.to_thread(events.read_text, encoding="utf-8")).splitlines()
    kept = [line for line in lines if json.loads(line)["type"] != "user_turn"]
    assert len(kept) < len(lines)
    await asyncio.to_thread(events.write_text, "\n".join(kept) + "\n", encoding="utf-8")

    mock = _says()
    second = await fleet.start(tmp_path / "d", provider=mock)
    async with window(second) as ws:
        got = await ask(ws, json.loads(_frame(sid, "hello", mid)), "user_message_accepted")
        assert got["type"] == "user_message_accepted"
        await asyncio.sleep(0.2)
    assert _turns(second, sid) == []
    assert mock.calls == []


async def test_a_message_the_restart_held_is_not_doubled(tmp_path: Path) -> None:
    """It waits for Send: killed after the queue file was written, before anything else was."""
    held, ran = str(uuid.uuid4()), str(uuid.uuid4())
    events = [
        UserTurn(session_id=SID, turn_id=ran, content="ran", seq=1),
        TurnComplete(session_id=SID, tokens=1, cost=0, tier="brain", duration=1, seq=2),
    ]
    daemon = await _restored(tmp_path, [{**_row(held, "wait"), "held": True}], events)
    try:
        sess = daemon.session_registry.get(SID)
        assert sess is not None
        for message_id in (held, ran):
            reply = await daemon._dispatch_message(_frame(SID, "wait", message_id), None)
            assert reply is not None
            assert json.loads(reply)["type"] == "user_message_accepted"
        assert [m.id for m in sess.held_messages] == [held]
        assert not sess.turn_in_flight
        # Removed by the person: a window that comes back late sends nothing.
        gone = json.dumps({"type": "remove_queued", "session_id": SID, "queued_id": held})
        assert await daemon._dispatch_message(gone, None) is None
        await daemon._dispatch_message(_frame(SID, "wait", held), None)
        assert not sess.turn_in_flight
    finally:
        await _stop(daemon)


async def test_a_waiting_or_steering_message_is_queued_once(tmp_path: Path, fleet: Fleet) -> None:
    """Paused at a cap: a chat paused as stuck would take the messages up at once."""
    work = tmp_path / "ws"
    (work / ".tst").mkdir(parents=True)
    (work / ".tst" / "config.yaml").write_text("caps:\n  max_iterations: 2\n", encoding="utf-8")
    daemon = await fleet.start(tmp_path / "d", provider=same_read(work))
    behind, steer = str(uuid.uuid4()), str(uuid.uuid4())
    async with window(daemon) as ws:
        sid = await paused_session(ws, work, "iteration cap exceeded")
        for _ in range(2):
            await ask(ws, json.loads(_frame(sid, "then b", behind)), "user_message_accepted")
            await ask(
                ws, json.loads(_frame(sid, "and c", steer, steer=True)), "user_message_accepted"
            )
        rows = await asyncio.to_thread(SessionPersist(tmp_path / "d").load_queue, sid)
        assert [r["id"] for r in rows] == [behind, steer]


async def test_a_copy_of_a_message_a_stuck_chat_took_up_is_not_read_twice(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A message gets a chat paused as stuck going again, so its copy finds the queue empty."""
    stuck_after(monkeypatch)
    work = tmp_path / "ws"
    work.mkdir()
    daemon = await fleet.start(tmp_path / "d", provider=same_read(work))
    behind, steer, last = (str(uuid.uuid4()) for _ in range(3))

    async def send_and_wait(content: str, mid: str, **more: Any) -> dict[str, Any]:
        frame: dict[str, Any] = json.loads(_frame(sid, content, mid, **more))
        await ask(ws, frame, "user_message_accepted")
        for _ in range(2000):
            if mid in _turns(daemon, sid):
                return frame
            await asyncio.sleep(0.01)
        pytest.fail(f"{content!r} never reached the chat")

    async with window(daemon) as ws:
        sid = await paused_session(ws, work)
        for frame in (
            await send_and_wait("then b", behind),
            await send_and_wait("and c", steer, steer=True),
        ):
            await ask(ws, frame, "user_message_accepted")
        # Messages are read in the order they came, so a copy would be in before this one.
        await send_and_wait("that is all", last)
        assert _turns(daemon, sid)[1:] == [behind, steer, last]


async def test_a_copy_that_arrives_while_the_first_is_read_waits_for_it(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The socket dropped while the engine was still reading the files."""
    daemon = await fleet.start(tmp_path / "d", provider=_says())
    reading, go = threading.Event(), threading.Event()
    real = attachments.decode_attachments

    def slow(*args: Any, **kwargs: Any) -> Any:
        reading.set()
        go.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr("tstd.daemon.decode_attachments", slow)
    note = [{"name": "note.txt", "content_b64": "aGk="}]
    mid = str(uuid.uuid4())
    async with window(daemon) as one, window(daemon) as two:
        sid = await _open(one, tmp_path / "ws")
        await one.send(_frame(sid, "read it", mid, attachments=note))
        assert await asyncio.to_thread(reading.wait, 10)
        await two.send(_frame(sid, "read it", mid, attachments=note))
        await asyncio.sleep(0.1)
        go.set()
        for ws in (one, two):
            assert (await recv_until(ws, _is("user_message_accepted")))["message_id"] == mid
        # Refused twice, not confirmed: the copy is judged like the first.
        bad = [{"name": "x.bin", "content_b64": "AAEC/w=="}]
        other = str(uuid.uuid4())
        for ws in (one, two):
            reply = await ask(
                ws,
                json.loads(_frame(sid, "and this", other, attachments=bad)),
                "user_message_accepted",
            )
            assert (reply["type"], reply["in_reply_to"]) == ("error", "user_message")
        # The receipt says saved; the turn itself starts just after. Wait it
        # out, so a second one would show.
        await _attached(one, sid)
        await _until(one, _is("turn_complete"))
    assert _turns(daemon, sid) == [mid]


async def test_an_accepted_message_is_confirmed_even_where_a_new_one_is_refused(
    tmp_path: Path,
) -> None:
    held = str(uuid.uuid4())
    daemon = await _restored(tmp_path, [_row(held, "wait")], [])
    try:
        daemon._drain.hold_for(60)
        known = await daemon._dispatch_message(_frame(SID, "wait", held), None)
        assert known is not None and json.loads(known)["type"] == "user_message_accepted"
        new = await daemon._dispatch_message(_frame(SID, "x", str(uuid.uuid4())), None)
        assert new is not None and json.loads(new)["code"] == "daemon_draining"
    finally:
        await _stop(daemon)


async def test_a_refusal_names_the_message_it_refuses(tmp_path: Path, fleet: Fleet) -> None:
    """Two sends can be on their way: the window gives back the refused one."""
    daemon = await fleet.start(tmp_path / "d", provider=_says())
    mid = str(uuid.uuid4())
    async with window(daemon) as ws:
        gone = await ask(ws, json.loads(_frame("no-such-chat", "hello", mid)), "error")
        assert gone["message_id"] == mid

        sid = await _open(ws, tmp_path / "ws")
        await _attached(ws, sid)
        file = {"name": "a.bin", "content_b64": "AAAA"}
        bad = await ask(ws, json.loads(_frame(sid, "see", mid, attachments=[file])), "error")
        assert (bad["message_id"], bad["in_reply_to"]) == (mid, "user_message")
        # Refused is not taken: the same message can still be sent.
        await ask(ws, json.loads(_frame(sid, "see", mid)), "user_message_accepted")

        unnamed = await ask(ws, json.loads(_frame(sid, "see", None, attachments=[file])), "error")
        assert unnamed.get("message_id") is None


async def test_a_client_without_ids_is_served_as_before(tmp_path: Path, fleet: Fleet) -> None:
    daemon = await fleet.start(tmp_path / "d", provider=_says())
    async with window(daemon) as ws:
        sid = await _open(ws, tmp_path / "ws")
        await _attached(ws, sid)
        seen: list[str] = []
        for _ in range(2):
            await ws.send(_frame(sid, "hello", None))
            while (frame := await recv_until(ws, lambda _f: True))["type"] != "turn_complete":
                seen.append(frame["type"])
        assert "user_message_accepted" not in seen
    assert len(_turns(daemon, sid)) == 2


async def test_an_id_that_is_not_a_uuid_is_refused(tmp_path: Path) -> None:
    """It becomes the turn's id, which a restore writes into a commit message."""
    daemon = await _restored(tmp_path, [], [])
    try:
        for bad in ("../../x", f"{uuid.uuid4()}\n", f"{uuid.uuid4()}\nLog-Seq: 1", ""):
            reply = await daemon._dispatch_message(_frame(SID, "hello", bad), None)
            assert reply is not None
            assert json.loads(reply)["type"] == "error"
            assert json.loads(reply)["in_reply_to"] == "user_message"
    finally:
        await _stop(daemon)


async def test_a_message_to_another_computer_keeps_its_id(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeKeychain().install(monkeypatch)
    b = await fleet.start(tmp_path / "b", provider=_says())
    a = await fleet.start(tmp_path / "a")
    mid = str(uuid.uuid4())
    async with window(b) as b_screen, window(a, [*VIEWER, "replay_done"]) as hub:
        sid = await _open(b_screen, tmp_path / "ws-b")
        remote = f"{sid}:{await _pair(hub, b)}"
        await _attached(hub, remote)
        done = await _until(hub, _for(remote, "replay_done"))
        # The engine that owns the chat says it knows ids, not the one asked.
        assert done["message_ids"] is True
        for _ in range(2):
            await hub.send(_frame(remote, "hello", mid))
            got = await _until(hub, _for(remote, "user_message_accepted"))
            assert (got["type"], got["message_id"]) == ("user_message_accepted", mid)
        await _until(hub, _for(remote, "turn_complete"))
    assert _turns(b, sid) == [mid]


async def test_the_handshake_says_the_engine_knows_ids(tmp_path: Path, fleet: Fleet) -> None:
    from websockets.asyncio.client import connect

    from tests.machine_helpers import hello

    daemon = await fleet.start(tmp_path / "d")
    async with connect(f"ws://127.0.0.1:{daemon.ws_server.port}/") as ws:
        await ws.send(hello(daemon.ws_server.token, None))
        assert json.loads(await ws.recv())["message_ids"] is True


def test_a_newer_versions_folder_gets_no_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    persist = SessionPersist(tmp_path)
    monkeypatch.setattr(data_version, "_read_only", NewerData(format=9, written_by="9.9.9"))
    persist.append_accepted("s1", "m1")
    assert list(tmp_path.iterdir()) == []
