"""What waited behind a turn that a restart cut follows it by itself (TD-5587).

After a Stop, a pause or a second crash it waits for the person's Send, as after every
restart before. ``test_goes_on.py`` has the tools: a crash is a copy of the data folder.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import loopback_serve
from tests.test_goes_on import (
    _LONG,
    _asked,
    _at_the_long_one,
    _chat,
    _crash,
    _daemon,
    _ended,
    _of,
    _place,
    quiet,
)
from tests.test_server_wait import _call, _say, _turns, _until
from tstd import session_lifecycle
from tstd.boundary_config import BoundaryConfig, CapsSection
from tstd.mock import MockProvider, Script
from tstd.protocol import DaemonEvent, QueuedMessages, RunPermissions, TurnComplete, UserTurn
from tstd.provider import ChatMessage, content_as_text
from tstd.queued_messages import queue_rows, waited_between_turns
from tstd.session import QueuedUserMessage, Session
from tstd.session_persist import SessionPersist

PICTURE = {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}


@pytest.fixture(autouse=True)
def _loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    return folder


def _model(messages: list[ChatMessage]) -> Script:
    """The first message needs a long command. What came of it, and each other message, gets
    a line."""
    last = messages[-1]
    said = content_as_text(last.content)
    if last.role == "user" and said.startswith("Go."):
        return _call("shell", command=_LONG)
    return _say("I see." if last.role == "tool" else f"Done: {said}")


def _said(session: Session) -> list[str]:
    return [e.content for e in _of(session, UserTurn)]


def _said_to(messages: list[ChatMessage]) -> list[ChatMessage]:
    return [m for m in messages if m.role == "user"]


def _held(session: Session) -> list[str]:
    lists = _of(session, QueuedMessages)
    shown = [m.queued_id for m in lists[-1].messages] if lists else []
    assert [m.id for m in session.held_messages] == shown
    return [m.display for m in session.held_messages]


def _listed(session: Session) -> list[str]:
    """What the window shows as sent and not begun yet."""
    newest = _of(session, QueuedMessages)[-1].following
    assert [m.queued_id for m in newest] == [m.id for m in session.following_messages]
    return [m.content for m in newest]


def _asked_of(mock: MockProvider) -> list[ChatMessage]:
    return [m for call in mock.calls for m in _said_to(call.messages)]


async def _nothing_more(session: Session, turns: int) -> None:
    await asyncio.sleep(0.3)
    assert len(_turns(session)) == turns and not session.turn_in_flight


@pytest.mark.parametrize("ending", ["stop", "crash"])
async def test_the_messages_that_waited_follow_the_turn_that_goes_on(
    tmp_path: Path, work: Path, ending: str
) -> None:
    data = after = tmp_path / "d"
    config = quiet()
    config.vision_models = ["test-*"]
    async with _daemon(data, _model, config=config) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _at_the_long_one(first, work)
        shown = QueuedUserMessage(
            display="Like this. [Images attached: a.png]",
            provider=[{"type": "text", "text": "Like this."}, PICTURE],
        )
        await first.add_user_message(shown)
        await first.add_user_message("And this.")
        await first.add_user_message("Only the blue one.", steer=True)
        rows = (data / "sessions" / first.id / "queued.json").read_text("utf-8")
        assert "base64" not in rows
        if ending == "crash":
            after = _crash(data, tmp_path / "copy")
    async with _daemon(after, _model, config=config) as (daemon, mock):
        session = _chat(daemon, first.id)
        assert not (await _ended(session, 3)).failed
        assert _said(session) == ["Go.", "Only the blue one.", shown.display, "And this."]
        steer = _of(session, UserTurn)[1].steer
        assert steer is not None and steer.turn_id == _of(session, UserTurn)[0].turn_id
        (listed,) = _of(session, QueuedMessages)
        waited = [shown.display, "And this.", "Only the blue one."]
        assert [(m.content, m.images_dropped) for m in listed.following] == [
            (text, 0) for text in waited
        ]
        assert not listed.messages and _held(session) == []
        assert session.following_messages == []
        # The picture is there, too.
        assert any(isinstance(m.content, list) and PICTURE in m.content for m in _asked_of(mock))
        await _nothing_more(session, 3)
        assert not list((after / "sessions" / first.id).glob("queued*"))
    assert (work / "log.txt").read_text() == "begun\n"


async def test_what_follows_is_listed_until_its_turn_and_can_be_taken_out(
    tmp_path: Path, work: Path
) -> None:
    data = tmp_path / "d"

    def again(messages: list[ChatMessage]) -> Script:
        """The turn that goes on begins the long command anew, so the others wait."""
        return _call("shell", command=_LONG) if len(_said_to(messages)) == 1 else _say("Yes.")

    async with _daemon(data, again) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _at_the_long_one(first, work)
        for text in ("Two.", "Three.", "Four."):
            await first.add_user_message(text)
        copy = _crash(data, tmp_path / "copy")
    async with _daemon(copy, again) as (daemon, _):
        session = _chat(daemon, first.id)
        await _until(lambda: (work / "log.txt").read_text().count("begun") == 2, 20.0)
        assert _listed(session) == ["Two.", "Three.", "Four."] and _held(session) == []
        two, three, _four = (m.id for m in session.following_messages)

        async def asks(what: str, queued_id: str) -> str | None:
            frame = {"type": what, "session_id": session.id, "queued_id": queued_id}
            refused = await daemon._dispatch_message(json.dumps(frame), None)
            return None if refused is None else str(json.loads(refused)["code"])

        assert await asks("send_queued", two) == "queued_not_found"  # nobody has to send it
        assert await asks("remove_queued", two) is None
        assert _listed(session) == ["Three.", "Four."]
        rows = daemon._session_persist.load_queue(session.id)
        assert [row["display"] for row in rows] == ["Three.", "Four."]
        assert session.pending_user_messages == 2
        await session.stop_turn()
        await _ended(session, 3)
        assert _said(session) == ["Go.", "Three.", "Four."]
        assert await asks("remove_queued", three) == "queued_not_found"
        await _nothing_more(session, 3)


async def _waits_for_send(daemon: Any, sid: str, texts: list[str], turns: int) -> Session:
    await daemon._ensure_restored(sid)
    session = _chat(daemon, sid)
    assert _held(session) == texts
    assert len(_turns(session)) == turns
    return session


async def test_after_a_stop_they_wait(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "d"
    async with _daemon(data, _model) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _at_the_long_one(first, work)
        await first.add_user_message("Two.")
        add = first.event_log.add
        release = asyncio.Event()

        async def hold_end(event: DaemonEvent) -> DaemonEvent:
            if isinstance(event, TurnComplete):
                await release.wait()
            return await add(event)

        monkeypatch.setattr(first.event_log, "add", hold_end)
        try:
            stop = asyncio.create_task(first.stop_turn())
            await _until(lambda: _place(data, first.id) is None)
            copy = _crash(data, tmp_path / "copy")
        finally:
            release.set()
        await stop
    async with _daemon(copy, _model) as (daemon, mock):
        session = await _waits_for_send(daemon, first.id, ["Two."], 1)
        await _nothing_more(session, 1)
        assert not mock.calls
        assert await session.send_held(session.held_messages[0].id)
        assert not (await _ended(session, 2)).failed
        assert _said(session) == ["Go.", "Two."]


@pytest.mark.parametrize("ending", ["stop", "crash"])
async def test_after_a_pause_they_wait(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    data = after = tmp_path / "d"
    caps, read = CapsSection(max_iterations=1), session_lifecycle.boundary_from_mapping

    def with_caps(*args: Any) -> BoundaryConfig:
        config = read(*args)
        config.caps = caps
        return config

    monkeypatch.setattr(session_lifecycle, "boundary_from_mapping", with_caps)
    (work / "a.txt").write_text("a\n")

    def reads(messages: list[ChatMessage]) -> Script:
        words = messages[-1].role == "tool" or "Two." in content_as_text(messages[-1].content)
        return _say("Read.") if words else _call("fs_read", path="a.txt")

    async with _daemon(data, reads, ask=True) as (daemon, _):
        first = await _asked(daemon, work, "Read it.")
        await _until(lambda: first.state == "paused")
        await first.add_user_message("Two.")
        if ending == "crash":
            after = _crash(data, tmp_path / "copy")
    async with _daemon(after, reads, ask=True) as (daemon, mock):
        session = await _waits_for_send(daemon, first.id, ["Two."], 0)
        await _until(lambda: session.state == "paused")
        assert not mock.calls
        caps.max_iterations = None
        await session.resume()
        assert not (await _ended(session, 1)).failed
        await _nothing_more(session, 1)
        assert _held(session) == ["Two."]


async def test_after_a_second_crash_they_wait_until_the_person_sends_them(
    tmp_path: Path, work: Path
) -> None:
    """Also when the person lets the turn go on, and it is cut once more."""
    copies = [tmp_path / "d", *(tmp_path / f"copy{n}" for n in range(3))]

    def again(_: list[ChatMessage]) -> Script:
        return _call("shell", command=_LONG)

    sid, log = "", work / "log.txt"

    async def paused(session: Session) -> None:
        await _until(lambda: session.state == "paused")

    for number in range(3):
        async with _daemon(copies[number], again) as (daemon, _):
            session = _chat(daemon, sid) if sid else await _asked(daemon, work, "Go.")
            sid = session.id
            if number == 0:
                await _at_the_long_one(session, work)
                await session.add_user_message("Two.")
            elif number == 1:
                await _until(lambda: log.read_text().count("begun") == 2, 20.0)
                assert _held(session) == [], "after one crash they follow"
            else:
                await paused(session)
                assert _held(session) == ["Two."]
                await session.resume()
                await _until(lambda: log.read_text().count("begun") == 3, 20.0)
            _crash(copies[number], copies[number + 1])
    async with _daemon(copies[3], [_say("I leave it.")]) as (daemon, _):
        session = _chat(daemon, sid)
        assert not (await _ended(session, 1)).failed
        await _nothing_more(session, 1)
        assert _held(session) == ["Two."] and _said(session) == ["Go."]


def _busy(session: Session) -> None:
    """The loop takes no message, as while the setup command of a worktree runs."""
    session.worktree_ready = asyncio.Event()


@pytest.mark.parametrize("ending", ["quit", "crash"])
@pytest.mark.parametrize("before", [[], ["One."]], ids=["new chat", "after a turn"])
async def test_what_waited_between_two_turns_begins_by_itself(
    tmp_path: Path, work: Path, before: list[str], ending: str
) -> None:
    data = after = tmp_path / "d"
    config = quiet()
    config.vision_models = ["test-*"]
    async with _daemon(data, _model, config=config) as (daemon, _):
        raw = await daemon._start_session(str(work))
        assert raw is not None
        first = _chat(daemon, str(json.loads(raw)["session_id"]))
        for text in before:
            await first.add_user_message(text)
            await _ended(first, 1)
            await _until(lambda: not first.turn_in_flight)
        _busy(first)
        parts = [{"type": "text", "text": "Two."}, PICTURE]
        await first.add_user_message(QueuedUserMessage(display="Two.", provider=parts))
        await first.add_user_message("Three.")
        if ending == "crash":
            after = _crash(data, tmp_path / "copy")
    async with _daemon(after, _model, config=config) as (daemon, mock):
        session = _chat(daemon, first.id)  # nobody opened it
        turns = len(before) + 2
        assert not (await _ended(session, turns)).failed
        assert _said(session) == [*before, "Two.", "Three."]
        (listed,) = _of(session, QueuedMessages)
        assert [m.content for m in listed.following] == ["Two.", "Three."]
        assert not listed.messages and _held(session) == []
        assert any(isinstance(m.content, list) and PICTURE in m.content for m in _asked_of(mock))
        await _nothing_more(session, turns)


async def _waits_unopened(daemon: Any, sid: str, texts: list[str], turns: int) -> Session:
    """The start did not open the chat, and once a window does its messages wait."""
    assert daemon.session_registry.get(sid) is None
    return await _waits_for_send(daemon, sid, texts, turns)


@pytest.mark.parametrize("why", ["a stop", "a pause", "its folder is gone", "its log is gone"])
async def test_between_two_turns_they_wait_after(tmp_path: Path, work: Path, why: str) -> None:
    data = tmp_path / "d"
    async with _daemon(data, _model) as (daemon, _):
        first = await _asked(daemon, work, "Go." if why == "a stop" else "One.")
        if why == "a stop":
            await _at_the_long_one(first, work)
            await first.stop_turn()
        await _ended(first, 1)
        await _until(lambda: not first.turn_in_flight)
        if why == "a pause":
            await first.set_state("paused")
        _busy(first)
        await first.add_user_message("Two.")
        copy = _crash(data, tmp_path / "copy")
    if why == "its folder is gone":
        shutil.rmtree(work)
    if why == "its log is gone":
        (copy / "sessions" / first.id / "events.jsonl").unlink()
    async with _daemon(copy, _model) as (daemon, mock):
        turns = 0 if why == "its log is gone" else 1
        session = await _waits_unopened(daemon, first.id, ["Two."], turns)
        await _nothing_more(session, turns)
        assert not mock.calls


async def test_what_was_held_stays_held_when_the_others_follow(tmp_path: Path, work: Path) -> None:
    """And what a ``tst run`` sent waits, too."""
    data = tmp_path / "d"
    async with _daemon(data, _model) as (daemon, _):
        first = await _asked(daemon, work, "One.")
        await _ended(first, 1)
        await _until(lambda: not first.turn_in_flight)
        _busy(first)
        command = QueuedUserMessage(display="run", provider="run", wait_for_server=False)
        await first.add_user_message(command)
        first.held_messages = [QueuedUserMessage(display="Old.", provider="Old.", held=True)]
        await first.add_user_message("Two.")
        copy = _crash(data, tmp_path / "copy")
    async with _daemon(copy, _model) as (daemon, _):
        session = _chat(daemon, first.id)
        assert not (await _ended(session, 2)).failed
        await _nothing_more(session, 2)
        assert _said(session) == ["One.", "Two."] and _held(session) == ["Old.", "run"]


async def test_behind_a_turn_that_cannot_go_on_the_chat_still_says_that_it_was_cut(
    tmp_path: Path, work: Path
) -> None:
    """An older version wrote no place for its turn."""
    data = tmp_path / "d"
    async with _daemon(data, _model) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _at_the_long_one(first, work)
        await first.add_user_message("Two.")
        copy = _crash(data, tmp_path / "copy")
    (copy / "sessions" / first.id / "turn.json").unlink()
    async with _daemon(copy, _model) as (daemon, mock):
        (row,) = json.loads(await daemon._handle_list_sessions())["sessions"]
        assert (row["attention"], row["busy"]) == ("cut_off", False)
        await _waits_unopened(daemon, first.id, ["Two."], 1)
        assert not mock.calls


@pytest.mark.parametrize("picture", [False, True])
def test_grok_gets_no_message_whose_picture_is_lost_unasked(picture: bool) -> None:
    """It is sent the text alone. What came behind that message waits with it."""
    content: Any = [{"type": "text", "text": "Two."}, PICTURE] if picture else "Two."
    both = [
        QueuedUserMessage(display="Two.", provider=content),
        QueuedUserMessage(display="Three.", provider="Three."),
    ]
    rows = queue_rows(both)
    assert waited_between_turns(rows, [], engine="native")
    assert waited_between_turns(rows, [], engine="grok") is not picture


async def test_what_a_command_sent_waits_while_the_others_follow(
    tmp_path: Path, work: Path
) -> None:
    """``tst run`` has ended with the engine: nobody reads its answer."""
    data = tmp_path / "d"
    async with _daemon(data, _model) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _at_the_long_one(first, work)
        for text, more in (
            ("run one", {"wait_for_server": False}),
            ("run two", {"run_permissions": RunPermissions(deny=[{"tool": "shell"}])}),
            ("Two.", {}),
        ):
            await first.add_user_message(QueuedUserMessage(display=text, provider=text, **more))
        copy = _crash(data, tmp_path / "copy")
    async with _daemon(copy, _model) as (daemon, _):
        session = _chat(daemon, first.id)
        assert not (await _ended(session, 2)).failed
        assert _said(session) == ["Go.", "Two."] and _held(session) == ["run one", "run two"]
        assert [m.content for m in _of(session, QueuedMessages)[-1].following] == ["Two."]
        await _nothing_more(session, 2)


async def test_a_picture_that_is_gone_is_said(tmp_path: Path, work: Path) -> None:
    data = tmp_path / "d"
    async with _daemon(data, _model) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _at_the_long_one(first, work)
        parts = [{"type": "text", "text": "Like this."}, PICTURE]
        await first.add_user_message(QueuedUserMessage(display="Like this.", provider=parts))
        copy = _crash(data, tmp_path / "copy")
    (file,) = (copy / "sessions" / first.id).glob("queued-*.json")
    file.write_text('[{"type": ')
    async with _daemon(copy, _model) as (daemon, mock):
        session = _chat(daemon, first.id)
        assert not (await _ended(session, 2)).failed
        told = content_as_text(mock.calls[-1].messages[-1].content)
        assert "1 attached image did not survive" in told


def test_the_pictures_are_written_once_and_go_with_their_message(tmp_path: Path) -> None:
    disk = SessionPersist(tmp_path)
    disk.prepare("s")
    row = {"id": "../a b", "display": "x", "provider": "x", "images_dropped": 1}
    parts = [{"type": "text", "text": "x"}, PICTURE]
    other = {"id": "b", "display": "y", "provider": "y", "images_dropped": 0}
    disk.save_queue("s", [{**row, "parts": parts}])
    (file,) = tmp_path.glob("sessions/s/queued-*.json")
    written = file.stat().st_ino
    disk.save_queue("s", [{**row, "parts": parts}, other])
    assert file.stat().st_ino == written and file.stat().st_mode & 0o777 == 0o600
    assert disk.load_queue("s") == [{**row, "parts": parts}, other]
    listed = json.loads((tmp_path / "sessions/s/queued.json").read_text("utf-8"))
    assert listed == [row, other]
    disk.save_queue("s", [other])
    assert not file.exists() and disk.load_queue("s") == [other]
