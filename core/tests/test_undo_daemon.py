"""The undo store in the engine: a real chat, a restart, the last chat, "Free up" (TD-5585)."""

from __future__ import annotations

import asyncio
import json
import shutil
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import eventually
from tests.test_artifacts import _open, _shutdown
from tests.test_dispatch import wait_for_turn
from tests.test_shell_tools import _python
from tests.test_two_daemons import _Steps
from tests.test_worktree import make_repo
from tests.test_worktree_daemon import _send, _turn, _wt_daemon
from tests.undo_kit import Snapshot, snapshot_of
from tstd import undo_keeper
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.protocol import DaemonEvent, RestoreFiles, UserTurn
from tstd.provider import ChatCompletionRequest, StreamChunk, content_as_text
from tstd.rewind_handlers import restore_files
from tstd.session import Session
from tstd.session_persist import SessionPersist
from tstd.undo_room import FOLDER_NAME

#: A command that rewrites a file, removes one and makes one in a new folder.
CHANGES = _python(
    "import os, pathlib; pathlib.Path('a.txt').write_text('new'); os.remove('b.txt'); "
    "os.mkdir('made'); pathlib.Path('made/c.txt').write_text('c')"
)


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    (project / "a.txt").write_text("a\n")
    (project / "b.txt").write_text("b\n")
    return project


def _files(project: Path) -> Snapshot:
    """Everything but TST Desk's own settings of the project."""
    found = snapshot_of(project)
    return {name: what for name, what in found.items() if name.split("/")[0] != ".tst"}


def _runs(*commands: str) -> _Steps:
    return _Steps(
        [
            script
            for command in commands
            for script in (
                Script(
                    kind="tool_call",
                    tool_name="shell",
                    tool_arguments=json.dumps({"command": command}),
                ),
                Script(kind="stream", content="Done."),
            )
        ]
    )


def _daemon(tmp_path: Path, provider: MockProvider | None = None) -> Daemon:
    daemon = Daemon(data_dir=tmp_path / "data", provider=provider)
    daemon.skip_all_approvals = True
    return daemon


def _turn_ids(daemon: Daemon, session_id: str) -> list[str]:
    session = daemon.session_registry.get(session_id)
    assert session is not None
    return [e.turn_id for e in session.event_log.all_events if isinstance(e, UserTurn)]


class _Window:
    """A connection of this computer's own window, as far as a reply needs one."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, payload: str) -> None:
        self.sent.append(payload)


async def _asks(daemon: Daemon, **message: Any) -> dict[str, Any]:
    """A message of the restore dialog, which is answered beside the connection."""
    window = _Window()
    assert await daemon._handle_message(json.dumps(message), window) is None
    named = f"restore:{message['session_id'][:8]}"
    await asyncio.gather(*(t for t in daemon._tasks if t.get_name() == named))
    if window.sent:
        reply: dict[str, Any] = json.loads(window.sent[-1])
        return reply
    session = daemon.session_registry.get(message["session_id"])
    assert session is not None
    said: dict[str, Any] = session.event_log.all_events[-1].model_dump(mode="json")
    return said


async def _back(daemon: Daemon, sid: str, turn_id: str) -> dict[str, Any]:
    """The dialog's two messages: what would change, and all of it that is ticked by itself."""
    there = {"session_id": sid, "turn_id": turn_id}
    preview = await _asks(daemon, type="preview_restore_files", **there)
    assert preview["type"] == "files_restore_preview", preview
    done = await _asks(daemon, type="restore_files", plan_id=preview["plan_id"], **there)
    assert done["type"] == "files_restored", done
    return done


def _kept(tmp_path: Path) -> set[str]:
    """The folders for which something is kept, by their names on the disk."""
    home = tmp_path / "data" / FOLDER_NAME / "folders"
    return {p.name for p in home.iterdir() if p.is_dir()} if home.exists() else set()


async def test_a_commands_changes_go_back_also_after_a_restart(tmp_path: Path) -> None:
    project = _project(tmp_path)
    was = _files(project)
    daemon = _daemon(tmp_path, _runs(CHANGES))
    sid = await _open(daemon, project)
    try:
        session = daemon.session_registry.get(sid)
        assert session is not None
        await _turn(daemon, session, "change it")
        assert set(_files(project)) == {"a.txt", "made", "made/c.txt"}
        turn = _turn_ids(daemon, sid)[0]
    finally:
        await _shutdown(daemon, sid)

    later = _daemon(tmp_path)
    try:
        later._prepare_restore()
        await later._ensure_restored(sid)
        done = await _back(later, sid, turn)
        assert sorted(done["restored"]) == ["a.txt", "b.txt"]
        assert done["removed"] == ["made/c.txt"]
        assert _files(project) == was
        # The undo of it, from the row that the window shows.
        ask = {"type": "preview_restore_files", "session_id": sid, "turn_id": turn}
        again = await _asks(later, **ask, undoes=done["seq"])
        assert {f["path"] for f in again["files"]} == {"a.txt", "b.txt", "made/c.txt"}
    finally:
        await _shutdown(later, sid)


async def test_a_message_whose_line_was_lost_can_be_gone_back_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Killed after the agent had the message and before the chat's log did (TD-5587): the
    line comes with the restart, and its point with it."""
    project, append = _project(tmp_path), SessionPersist.append_event
    killed, copied = tmp_path / "killed", threading.Event()

    def appends(self: SessionPersist, session_id: str, event: DaemonEvent) -> Any:
        if isinstance(event, UserTurn) and event.content == "and more" and not killed.exists():
            shutil.copytree(tmp_path / "data", killed / "data")
            shutil.copytree(project, killed / "project")
            copied.set()
        return append(self, session_id, event)

    monkeypatch.setattr(SessionPersist, "append_event", appends)
    more = _python("import os; open('more.txt', 'w').close(); os.remove('a.txt')")
    model = _runs(CHANGES, more)
    answers = model.chat_completion_stream

    async def answers_later(request: ChatCompletionRequest) -> AsyncIterator[StreamChunk]:
        """The copy is of one moment: nothing goes on while it is made."""
        if any("and more" in content_as_text(m.content) for m in request.messages):
            assert await asyncio.to_thread(copied.wait, 60)
        async for chunk in answers(request):
            yield chunk

    monkeypatch.setattr(model, "chat_completion_stream", answers_later)
    daemon = _daemon(tmp_path, model)
    daemon.config.loop.enforcement = "off"  # each message is its own command, and no more
    sid = await _open(daemon, project)
    try:
        session = daemon.session_registry.get(sid)
        assert session is not None and session.undo is not None
        await _turn(daemon, session, "change it")
        await session.undo.settle()
        await _turn(daemon, session, "and more")
    finally:
        await _shutdown(daemon, sid)
    kept = killed / "data" / "sessions" / sid
    assert "and more" in (kept / "conversation.json").read_text("utf-8")
    assert "and more" not in (kept / "events.jsonl").read_text("utf-8")
    shutil.rmtree(project)
    shutil.copytree(killed / "project", project, symlinks=True)
    was = _files(project)

    later = _daemon(killed, _runs(more))
    later.config.loop.enforcement = "off"
    try:
        later._prepare_restore()
        await later._ensure_restored(sid)
        revived = later.session_registry.get(sid)
        assert revived is not None
        await wait_for_turn(revived, 2)
        assert _files(project) != was
        done = await _back(later, sid, _turn_ids(later, sid)[1])
        assert (done["restored"], done["removed"]) == (["a.txt"], ["more.txt"])
        assert _files(project) == was
    finally:
        await _shutdown(later, sid)


async def test_what_is_kept_goes_with_the_projects_last_chat(tmp_path: Path) -> None:
    project = _project(tmp_path)
    daemon = _daemon(tmp_path, _runs(CHANGES, CHANGES.replace("'new'", "'newer'")))
    first = await _open(daemon, project)
    try:
        second = (await _send(daemon, {"type": "new_session", "session_id": first}))["session_id"]
        session = daemon.session_registry.get(first)
        assert session is not None
        await _turn(daemon, session, "change it")
        assert len(_kept(tmp_path)) == 1

        # A chat that is filed away still counts as one.
        await _send(daemon, {"type": "archive_session", "session_id": second, "archived": True})
        await _send(daemon, {"type": "delete_session", "session_id": first})
        await asyncio.gather(*(t for t in daemon._tasks if t.get_name() == "undo-of-deleted"))
        assert len(_kept(tmp_path)) == 1

        await _send(daemon, {"type": "delete_session", "session_id": second})
        await eventually(lambda: not _kept(tmp_path), within=10)
    finally:
        await _shutdown(daemon, first)


async def test_free_up_says_how_much_and_takes_all(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "table.csv").write_text("a line of a table\n" * 20_000)
    daemon = _daemon(tmp_path, _runs(CHANGES + " && " + _python("open('table.csv', 'w')")))
    sid = await _open(daemon, project)
    try:
        assert (await _send(daemon, {"type": "get_undo_size"}))["size_bytes"] == 0
        session = daemon.session_registry.get(sid)
        assert session is not None
        await _turn(daemon, session, "change it")
        said = await _send(daemon, {"type": "get_undo_size"})
        assert said["size_bytes"] > 0 and said["freed_bytes"] is None

        freed = await _send(daemon, {"type": "free_up_undo"})
        assert freed["type"] == "undo_size" and freed["freed_bytes"] > 0
        assert freed["size_bytes"] < said["size_bytes"]

        turn = _turn_ids(daemon, sid)[0]
        ask = {"type": "preview_restore_files", "session_id": sid, "turn_id": turn}
        gone = await _asks(daemon, **ask)
        assert (gone["type"], gone["code"]) == ("error", "restore_gone")
        assert (project / "a.txt").read_text() == "new"
    finally:
        await _shutdown(daemon, sid)


async def test_what_a_copy_brings_into_the_project_goes_back_there(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    was = _files(repo)
    daemon = _wt_daemon(tmp_path / "data", provider=_runs(_python("open('made.txt', 'w')")))
    daemon.skip_all_approvals = True
    sid = await _open(daemon, repo)
    try:
        session = daemon.session_registry.get(sid)
        assert session is not None and session.worktree is not None
        await _turn(daemon, session, "make it")
        assert _files(repo) == was
        merge = {"type": "close_worktree", "session_id": sid, "action": "merge"}
        asked = await _send(daemon, merge)
        if asked["type"] == "error":  # the new file is not committed: named, then taken along
            merged = await _send(daemon, {**merge, "files": asked["files"]})
            assert merged["type"] == "session_list", merged
        assert (repo / "made.txt").exists()

        done = await _back(daemon, sid, _turn_ids(daemon, sid)[0])
        assert done["removed"] == ["made.txt"]
        assert _files(repo) == was
    finally:
        await _shutdown(daemon, sid)


async def test_old_points_go_in_a_quiet_moment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked: list[Path] = []
    monkeypatch.setattr(undo_keeper, "_LOOK_S", 0.01)
    monkeypatch.setattr(undo_keeper, "expire", lambda data: looked.append(data) or 1)
    daemon = _daemon(tmp_path)
    busy = [True]
    keeper = undo_keeper.UndoKeeper(daemon.data_dir, daemon._session_store, lambda: busy[0])
    ended = asyncio.Event()
    task = asyncio.create_task(keeper.expire_daily(ended))
    await asyncio.sleep(0.1)
    assert looked == [], "not while a chat is at work"
    busy[0] = False
    await eventually(lambda: bool(looked), within=5)
    await asyncio.sleep(0.1)
    assert looked == [daemon.data_dir], "once a day"
    ended.set()
    await asyncio.wait_for(task, 5)
    await daemon._shutdown()


async def test_the_list_of_chats_says_when_a_restore_is_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A list that is sent meanwhile says that the chat is at work, so one has to follow."""
    daemon = _daemon(tmp_path, _runs(CHANGES))
    sid = await _open(daemon, _project(tmp_path))
    told: list[bool] = []

    async def push_rows(**_: Any) -> None:
        listed = json.loads(await daemon._handle_list_sessions())
        told.append(listed["sessions"][0]["busy"])

    async def slowly(session: Session, msg: RestoreFiles) -> str | None:
        session.folder_busy = "restoring files"
        daemon._announce_list()
        await eventually(lambda: told[-1:] == [True])
        return await restore_files(session, msg)

    try:
        session = daemon.session_registry.get(sid)
        assert session is not None
        await _turn(daemon, session, "change it")
        await eventually(lambda: daemon._list_push is None or daemon._list_push.done())
        monkeypatch.setattr(daemon.hub, "push_rows", push_rows)
        monkeypatch.setattr("tstd.daemon.restore_files", slowly)
        await _back(daemon, sid, _turn_ids(daemon, sid)[0])
        await eventually(lambda: told[-1:] == [False])
    finally:
        await _shutdown(daemon, sid)
