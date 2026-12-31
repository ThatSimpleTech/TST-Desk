"""Points before and after the agent's calls, through the app's own tools (TD-5585)."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest

from tests.undo_chat import Chat
from tstd import undo_calls, undo_look
from tstd.session import Session
from tstd.tools.covered import changes_files
from tstd.tools.registry import Tool, create_registry
from tstd.undo_calls import Folder, GrokTurn, folders_of, real_folder
from tstd.undo_store import UndoStore, close_all

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the commands are sh's")

NewChat = Callable[..., Chat]


@pytest.fixture
async def new_chat(tmp_path: Path) -> AsyncIterator[NewChat]:
    """Makes chats on one project (or on *top*), and ends what they leave running."""
    chats: list[Chat] = []
    project = tmp_path / "project"
    project.mkdir()
    (project / "a.txt").write_text("one\n")
    (project / "b.txt").write_text("one\n")

    def make(top: Path = project, folders: list[Folder] | None = None) -> Chat:
        chats.append(Chat(top, tmp_path / "data", folders))
        return chats[-1]

    yield make
    for chat in chats:
        await chat.session.shell_jobs.stop_all()
        await chat.undo.settle()
    close_all(tmp_path / "data")


# ── What gets points ─────────────────────────────────────────────────────


async def test_a_command_a_write_and_an_edit_are_the_chats(new_chat: NewChat) -> None:
    chat = new_chat()
    was = chat.snapshot()
    turn = await chat.says()
    await chat.shell("rm a.txt; mkdir new; echo x > new/x.txt")
    assert (await chat.calls("fs_write", path="w.txt", content="w\n")).status == "success"
    edit = await chat.calls("fs_edit", path="b.txt", old_string="one", new_string="two")
    assert edit.status == "success"
    changed = await chat.changed(turn)
    assert changed == {
        "a.txt": ("removed", "this"),
        "b.txt": ("changed", "this"),
        "new/x.txt": ("added", "this"),
        "w.txt": ("added", "this"),
    }
    await chat.back_to(turn)
    assert chat.snapshot() == was


async def test_what_happened_between_two_calls_is_not_the_chats(new_chat: NewChat) -> None:
    chat = new_chat()
    turn = await chat.says()
    await chat.shell("echo two > a.txt")
    await chat.undo.settle()
    (chat.top / "b.txt").write_text("by hand\n")
    await chat.shell("echo c > c.txt")
    changed = await chat.changed(turn)
    assert changed["a.txt"][1] == changed["c.txt"][1] == "this"
    assert changed["b.txt"] == ("changed", "hand")


async def test_a_command_that_only_reads_gets_no_points(
    new_chat: NewChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = new_chat()
    kinds: list[str] = []
    point = UndoStore.point

    def noted(self: UndoStore, session: str, seq: int, kind: str, *more: object) -> object:
        kinds.append(kind)
        return point(self, session, seq, kind, *more)  # type: ignore[arg-type]

    monkeypatch.setattr(UndoStore, "point", noted)
    await chat.says()
    assert "one" in (await chat.shell("cat a.txt")).output
    await chat.calls("fs_read", path="a.txt")
    await chat.undo.settle()
    assert kinds == ["turn"]
    await chat.shell("touch t")
    await chat.undo.settle()
    assert kinds == ["turn", "before", "after"]


def test_which_tools_can_change_files() -> None:
    tools = {t.name: t for t in create_registry(accessibility=True).list_tools()}
    named = {name for name, tool in tools.items() if changes_files(tool, False)}
    assert named == {
        "shell",
        "fs_write",
        "fs_edit",
        "github_git",
        "desktop_act",
        "desktop_click",
        "desktop_launch",
        "desktop_press_keys",
        "desktop_type",
    }
    assert not changes_files(tools["shell"], True)


def outside(read_only: bool) -> Tool:
    return Tool(
        name="srv__do",
        description="an outside tool",
        parameters={"type": "object", "properties": {}},
        side_effect_class="auto",
        parallel_safe=False,
        path_fields=(),
        host_fields=(),
        mutates=False,
        provenance="mcp:srv",
        read_only=read_only,
    )


async def test_an_outside_tool_is_covered(new_chat: NewChat) -> None:
    chat = new_chat()

    async def handler(session: object, tool_call_id: str) -> str:
        await asyncio.to_thread((chat.top / "made.txt").write_text, "by the server\n")
        return "done"

    chat.dispatcher.registry.register(outside(False))
    chat.dispatcher.register_handler("srv__do", handler)
    turn = await chat.says()
    assert (await chat.calls("srv__do")).status == "success"
    assert await chat.changed(turn) == {"made.txt": ("added", "this")}
    assert changes_files(outside(False), False) and not changes_files(outside(True), False)


# ── However a call ends ──────────────────────────────────────────────────


async def test_a_command_that_runs_out_of_time(new_chat: NewChat) -> None:
    chat = new_chat()
    turn = await chat.says()
    result = await chat.shell("echo two > a.txt; sleep 30", timeout_secs=1, on_timeout="kill")
    assert "timed out" in result.output
    assert await chat.changed(turn) == {"a.txt": ("changed", "this")}


async def test_a_command_that_fails(new_chat: NewChat) -> None:
    chat = new_chat()
    turn = await chat.says()
    await chat.shell("rm b.txt; exit 3")
    assert await chat.changed(turn) == {"b.txt": ("removed", "this")}


async def test_a_command_that_the_person_stops(new_chat: NewChat) -> None:
    chat = new_chat()
    turn = await chat.says()
    call = asyncio.create_task(chat.shell("echo two > a.txt; sleep 30"))
    await until(chat.top / "a.txt", "two\n")
    chat.session._stop_turn_event.set()  # as Stop does while a turn runs
    assert "stopped" in (await call).output
    assert await chat.changed(turn) == {"a.txt": ("changed", "this")}


async def test_a_call_that_is_cut_off(new_chat: NewChat) -> None:
    chat = new_chat()
    turn = await chat.says()
    call = asyncio.create_task(chat.shell("echo two > a.txt; sleep 30"))
    await until(chat.top / "a.txt", "two\n")
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert await chat.changed(turn) == {"a.txt": ("changed", "this")}


# ── What goes on after the call ──────────────────────────────────────────


async def until(path: Path, text: str) -> None:
    """Until a command has written *text*; nobody tells of it."""

    def wait() -> None:
        while not path.exists() or path.read_text() != text:
            time.sleep(0.02)

    await asyncio.to_thread(wait)


async def its_job(chat: Chat) -> None:
    """Until the chat's one background job is over."""
    [job] = chat.session.shell_jobs.list()
    assert job.watcher is not None
    await job.watcher


#: A job's own changes, after its call returned: ticked in the dialog as "this" is.
OWN = ("this", "running")


async def test_a_background_job_is_the_chats_until_it_ends(new_chat: NewChat) -> None:
    chat = new_chat()
    turn = await chat.says()
    await chat.shell(
        "echo 1 > first; while [ ! -e go ]; do sleep 0.05; done; echo 2 > last", background=True
    )
    await until(chat.top / "first", "1\n")
    assert (await chat.changed(turn))["first"][1] in OWN
    (chat.top / "go").touch()
    await its_job(chat)
    changed = await chat.changed(turn)
    assert changed["first"][1] in OWN and changed["last"][1] in OWN
    (chat.top / "a.txt").write_text("by hand\n")
    assert (await chat.changed(turn))["a.txt"] == ("changed", "hand")


async def test_a_command_that_becomes_a_job(new_chat: NewChat) -> None:
    chat = new_chat()
    turn = await chat.says()
    await chat.shell(
        "echo 1 > first; sleep 1.5; echo 2 > last", timeout_secs=1, on_timeout="background"
    )
    await its_job(chat)
    changed = await chat.changed(turn)
    assert changed["first"][1] in OWN and changed["last"][1] in OWN


async def test_two_calls_of_one_name(new_chat: NewChat) -> None:
    """Some servers number their calls anew with every answer."""
    chat = new_chat()
    turn = await chat.says()
    await chat.shell("while [ ! -e go ]; do sleep 0.05; done; echo 2 > last", background=True)
    chat._calls = 0
    await chat.shell("echo c > c.txt; touch go")
    await its_job(chat)
    changed = await chat.changed(turn)
    assert changed["c.txt"][1] in OWN and changed["last"][1] in OWN


# ── Whose it is ──────────────────────────────────────────────────────────


async def test_an_edit_beside_another_chats_server_is_sure(new_chat: NewChat) -> None:
    chat, other = new_chat(), new_chat()
    await other.says()
    await other.shell("sleep 30", background=True)
    turn = await chat.says()
    await chat.calls("fs_write", path="a.txt", content="two\n")
    assert await chat.changed(turn) == {"a.txt": ("changed", "this")}


async def test_a_workers_change_is_the_chats(new_chat: NewChat) -> None:
    chat = new_chat()
    worker = Session(str(chat.top))
    worker.undo = chat.undo
    turn = await chat.says()
    await chat.dispatcher.dispatch("call_1", "shell", {"command": "echo w > w"}, session=worker)
    assert await chat.changed(turn) == {"w": ("added", "this")}


async def test_a_grok_turn_is_one_call(new_chat: NewChat) -> None:
    chat = new_chat()
    was = chat.snapshot()
    turn = await chat.says()
    covered = GrokTurn(chat.session)
    await covered.begins()
    (chat.top / "a.txt").unlink()
    (chat.top / "made").write_text("by Grok\n")
    covered.over()
    covered.over()
    changed = await chat.changed(turn)
    assert changed == {"a.txt": ("removed", "this"), "made": ("added", "this")}
    await chat.back_to(turn)
    assert chat.snapshot() == was


# ── The message's own point ──────────────────────────────────────────────


@pytest.fixture
def slow_first_look(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The first look takes as long as the one number in the list."""
    lasts = [0.6]
    whole = undo_look.Look.whole

    def slowly(self: undo_look.Look, *more: object) -> None:
        seconds, lasts[0] = lasts[0], 0.0
        until = time.monotonic() + seconds
        while time.monotonic() < until and not self.stop.is_set():
            time.sleep(0.01)
        whole(self, *more)  # type: ignore[arg-type]

    monkeypatch.setattr(undo_look.Look, "whole", slowly)
    monkeypatch.setattr(undo_calls, "SHOW_WAIT_S", 0.1)
    return lasts


async def test_the_first_call_waits_and_says_why(
    new_chat: NewChat, slow_first_look: list[float]
) -> None:
    chat = new_chat()
    turn = await chat.says()
    assert "one" in (await chat.shell("cat a.txt")).output  # reading doesn't wait
    assert chat.steps() == []
    await chat.shell("echo two > a.txt")
    assert chat.steps() == ["Keeping a copy of the project first, so that this can be undone"]
    assert await chat.changed(turn) == {"a.txt": ("changed", "this")}
    await chat.shell("echo three > a.txt")
    assert len(chat.steps()) == 1


async def test_stop_while_the_copy_is_made(new_chat: NewChat, slow_first_look: list[float]) -> None:
    slow_first_look[0] = 20.0
    chat = new_chat()
    await chat.says()
    began = time.monotonic()
    write = asyncio.create_task(chat.calls("fs_write", path="a.txt", content="two\n"))
    await asyncio.sleep(0.2)
    chat.session._stop_turn_event.set()  # as Stop does while a turn runs
    assert (await write).output == "Not run: the person pressed Stop."
    assert time.monotonic() - began < 5
    assert (chat.top / "a.txt").read_text() == "one\n"
    chat.undo.close()
    await asyncio.to_thread(close_all, chat.data)
    assert chat.notices() == []


async def test_a_steer_is_a_place_to_go_back_to(new_chat: NewChat) -> None:
    chat = new_chat()
    await chat.says("do it")
    await chat.shell("echo two > a.txt")
    steer = await chat.says("no, like this")
    await chat.shell("echo three > a.txt")
    await chat.back_to(steer)
    assert (chat.top / "a.txt").read_text() == "two\n"


# ── When the undo can't ──────────────────────────────────────────────────


async def test_a_full_disk_stops_no_command_and_is_said(
    new_chat: NewChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd.undo_index import Index

    def full(*_args: object, **_more: object) -> None:
        import errno

        raise OSError(errno.ENOSPC, "No space left on device")

    chat = new_chat()
    with monkeypatch.context() as patch:
        patch.setattr(Index, "add_point", full)
        turn = await chat.says()
        await chat.shell("echo two > a.txt")
        await chat.shell("echo three > a.txt")
        await chat.undo.settle()
    assert (chat.top / "a.txt").read_text() == "three\n"
    assert chat.notices() == ["undo_off"]
    assert await chat.undo.anchor(turn) is None
    later = await chat.says()
    await chat.shell("echo four > a.txt")
    assert await chat.changed(later) == {"a.txt": ("changed", "this")}
    with monkeypatch.context() as patch:
        patch.setattr(Index, "add_point", full)
        await chat.shell("echo five > a.txt")
        await chat.undo.settle()
    assert chat.notices() == ["undo_off", "undo_off"]  # it had worked in between


async def test_a_broken_undo_stops_no_command(
    new_chat: NewChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_more: object) -> None:
        raise ZeroDivisionError

    monkeypatch.setattr(UndoStore, "point", broken)
    chat = new_chat()
    await chat.says()
    assert (await chat.shell("echo two > a.txt")).status == "success"
    await chat.undo.settle()
    assert chat.notices() == ["undo_off"]


async def test_a_slow_folder_is_said_once(
    new_chat: NewChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd import undo_slow

    monkeypatch.setattr(undo_slow, "SLOW_LOOK_S", -1.0)
    chat = new_chat()
    turn = await chat.says()
    await chat.shell("echo two > b.txt")
    await chat.calls("fs_write", path="a.txt", content="two\n")
    await chat.says()
    await chat.shell("echo three > b.txt")
    await chat.undo.settle()
    assert chat.notices() == ["undo_slow"]
    assert (await chat.changed(turn))["a.txt"] == ("changed", "this")


async def test_a_slow_look_takes_commands_out_for_that_turn_only(
    new_chat: NewChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd import undo_slow

    chat = new_chat()
    was = chat.snapshot()
    limit = undo_slow.SLOW_LOOK_S
    monkeypatch.setattr(undo_slow, "SLOW_LOOK_S", -1.0)
    first = await chat.says("first")
    await chat.shell("echo two > a.txt")
    monkeypatch.setattr(undo_slow, "SLOW_LOOK_S", limit)
    await chat.shell("echo two > b.txt")
    assert (await chat.changed(first)) == {}

    second = await chat.says("second")
    middle = chat.snapshot()
    await chat.shell("echo three > a.txt; rm b.txt")
    assert await chat.changed(second) == {
        "a.txt": ("changed", "this"),
        "b.txt": ("removed", "this"),
    }
    preview = await chat.asks("second")
    assert preview["not_covered"] == []
    await chat.restores(preview)
    assert chat.snapshot() == middle != was
    assert {"path": ".", "why": "slow"} in (await chat.asks("first"))["not_covered"]

    # Slow once more, two turns after the first: it was said, and that is enough.
    await chat.says("third")
    await chat.undo.settle()
    monkeypatch.setattr(undo_slow, "SLOW_LOOK_S", -1.0)
    await chat.shell("echo four > a.txt")
    await chat.undo.settle()
    assert chat.notices() == ["undo_slow"]


# ── Where the chat works ─────────────────────────────────────────────────


async def test_the_folder_is_kept_with_the_chat(new_chat: NewChat, tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "project")
    chat = new_chat(link)
    first = await chat.says()
    await chat.shell("true && echo two > a.txt")
    assert chat.kept == [[real_folder(str(link), None), first, None]]
    await chat.undo.settle()
    again = new_chat(link, folders_of(chat.kept))
    again.session.id = chat.session.id
    assert (await again.anchor(first)).store is chat.store


async def test_a_command_that_puts_a_link_in_the_projects_place(
    new_chat: NewChat, tmp_path: Path
) -> None:
    chat = new_chat()
    was = chat.snapshot()
    turn = await chat.says()
    moved, top = tmp_path / "elsewhere", chat.top
    await chat.shell(f"mv '{top}' '{moved}' && ln -s '{moved}' '{top}'")
    assert top.is_symlink()
    after = await chat.says()
    store, start = await chat.anchor(turn)
    end = store.point(chat.session.id, after, "look", "")
    assert end is not None
    paths = [c.path for c in store.changed(start, end)]
    assert "." in paths
    assert not store.put_back(chat.session.id, after, start, paths).not_done
    assert not top.is_symlink() and chat.snapshot() == was


def test_a_link_that_leads_elsewhere_now_is_another_project(tmp_path: Path) -> None:
    one, two, link = tmp_path / "one", tmp_path / "two", tmp_path / "link"
    one.mkdir()
    two.mkdir()
    link.symlink_to(one)
    first = real_folder(str(link), None)
    assert first == os.path.realpath(one)
    link.unlink()
    link.symlink_to(two)
    assert real_folder(str(link), first) == os.path.realpath(two)
    one.rmdir()
    one.symlink_to(two)  # but this lies in the place of the first
    assert real_folder(str(link), first) == first


def test_rows_of_a_newer_build_are_left_out() -> None:
    assert folders_of([["/p", 3, None], "x", ["/q", None, 7], [1, 2, 3], ["/r"]]) == [
        Folder("/p", 3),
        Folder("/q", None, 7),
    ]
    assert folders_of(None) == []


async def test_a_copy_that_is_merged_back(new_chat: NewChat, tmp_path: Path) -> None:
    project = tmp_path / "project"
    shutil.copytree(project, tmp_path / "copy")
    chat = new_chat(tmp_path / "copy")
    was = new_chat().snapshot()
    turn = await chat.says()
    await chat.shell("echo two > a.txt")
    async with chat.undo.merging_into(str(project)):
        (project / "a.txt").write_text("two\n")
    chat.top, chat.session.workspace_path = project, str(project)
    changed = await chat.changed(turn)
    assert changed == {"a.txt": ("changed", "this")}
    later = await chat.says()
    await chat.undo.settle()
    (project / "b.txt").write_text("by hand\n")
    assert await chat.changed(later) == {"b.txt": ("changed", "hand")}
    await chat.back_to(turn)
    assert new_chat().snapshot() == was


async def test_a_merge_that_fails_moves_nobody(new_chat: NewChat, tmp_path: Path) -> None:
    (tmp_path / "copy").mkdir()
    chat = new_chat(tmp_path / "copy")
    turn = await chat.says()
    await chat.shell("echo two > a.txt")
    with pytest.raises(RuntimeError):
        async with chat.undo.merging_into(str(tmp_path / "project")):
            raise RuntimeError
    assert await chat.changed(turn) == {"a.txt": ("added", "this")}
    assert len(chat.undo.folders) == 1


# ── A restart in the middle ──────────────────────────────────────────────


async def test_a_turn_that_goes_on_after_a_restart(new_chat: NewChat) -> None:
    before = new_chat()
    turn = await before.says()
    await before.shell("echo two > a.txt")
    await before.undo.settle()
    chat = new_chat(folders=folders_of(before.kept))
    chat.session.id = before.session.id
    chat.session.event_log.replace(before.session.event_log.all_events)
    await chat.shell("echo c > c.txt")
    changed = await chat.changed(turn)
    assert changed == {"a.txt": ("changed", "this"), "c.txt": ("added", "this")}


async def test_a_turn_that_an_update_cut_has_no_point(new_chat: NewChat) -> None:
    """The app before the update ran calls in it that nobody took a point of."""
    old = new_chat()
    old.session.event_log._subscribers.clear()
    turn = await old.says()
    chat = new_chat()
    chat.session.id = old.session.id
    chat.session.event_log.replace(old.session.event_log.all_events)
    await chat.shell("echo c > c.txt")
    assert await chat.undo.anchor(turn) is None
    later = await chat.says()
    await chat.shell("echo d > c.txt")
    assert await chat.changed(later) == {"c.txt": ("changed", "this")}
