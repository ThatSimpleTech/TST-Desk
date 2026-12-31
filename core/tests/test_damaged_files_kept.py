"""TD-5569: a small file that cannot be read is kept before it is written anew, and told.

The stars, the pinned folders and every other small file that reads as empty
when it is damaged were lost with the next star or pin: the app said nothing
and kept no copy.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.machine_helpers import Fleet, ask, eventually, recv_until, window
from tstd import data_version, device_trust, phone_permissions, store_recovery
from tstd.artifacts import ArtifactStore
from tstd.context_pins import load_pins, pins_file
from tstd.desktop.permissions import FLAG_NAME, load_shown, mark_shown
from tstd.folder_trust import FolderTrustStore
from tstd.grok_loop import _load_grok_session_id
from tstd.protocol import UserTurn
from tstd.provider import ChatMessage
from tstd.remote_auth import REMOTE_TOKEN_FILE
from tstd.scheduler.template_check import TemplateDraft
from tstd.scheduler.templates import list_templates, save_template, templates_path
from tstd.session_persist import SessionPersist
from tstd.session_stars import load_session_stars, save_session_stars
from tstd.session_store import SessionStore
from tstd.store_recovery import kept_files
from tstd.ws import WebSocketServer

NOT_TEXT = b"ids:\n- one\n- tw\xff\n"
BROKEN = b"[unclosed"
ANOTHER_SHAPE = b"- just\n- a list\n"


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    made = Fleet(monkeypatch)
    try:
        yield made
    finally:
        await made.close()


async def _a_chat(data: Path, workspace: Path) -> SessionPersist:
    os.makedirs(workspace, exist_ok=True)
    persist = SessionPersist(data)
    persist.append_event("s1", UserTurn(session_id="s1", turn_id="t1", content="hello", seq=1))
    persist.save_conversation("s1", [ChatMessage(role="user", content="hello")])
    store = SessionStore(data)
    await store.upsert("s1", str(workspace), "idle")
    await store.flush()
    return persist


def _copy(path: Path, mark: str = "damaged") -> bytes:
    [kept] = path.parent.glob(f"{path.name}.{mark}-*")
    return kept.read_bytes()


@pytest.mark.parametrize("damage", [NOT_TEXT, BROKEN, ANOTHER_SHAPE])
@pytest.mark.parametrize(
    ("name", "store", "change", "answer"),
    [
        (
            "session_stars.yaml",
            "stars",
            {"type": "set_session_star", "session_id": "s1", "starred": True},
            "session_list",
        ),
        (
            "workspace_pins.yaml",
            "pins",
            {"type": "set_workspace_pin", "path": "/two", "pinned": True},
            "setup_state",
        ),
        (
            "folder_trust.yaml",
            "trust",
            {"type": "decide_folder_trust", "session_id": "s1", "trust": True},
            "boundary_update",
        ),
        ("coworker.yaml", "setting", {"type": "set_coworker", "enabled": True}, "setup_state"),
        (
            "memory.yaml",
            "setting",
            {"type": "set_load_global_memory", "enabled": True},
            "setup_state",
        ),
        (
            "cu-indicators.yaml",
            "setting",
            {
                "type": "set_cu_indicators",
                "glow": True,
                "agent_cursor": True,
                "show_on_real_display": True,
            },
            "setup_state",
        ),
        (
            "approvals.yaml",
            "setting",
            {"type": "set_skip_all_approvals", "enabled": False},
            "setup_state",
        ),
        (
            "remote-attach.yaml",
            "setting",
            {"type": "set_remote_attach", "enabled": False},
            "setup_state",
        ),
        (  # TD-5606
            "phone-permissions.yaml",
            "setting",
            {"type": "set_phone_permission", "capability": "mcp_servers", "enabled": True},
            "setup_state",
        ),
    ],
)
async def test_a_damaged_file_of_the_data_folder_is_kept_and_told(
    tmp_path: Path,
    fleet: Fleet,
    monkeypatch: pytest.MonkeyPatch,
    damage: bytes,
    name: str,
    store: str,
    change: dict[str, Any],
    answer: str,
) -> None:
    data = tmp_path / "data"
    await _a_chat(data, tmp_path / "ws")
    (data / name).write_bytes(damage)

    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        told = await ask(ws, {"type": "run_diagnostics"}, "store_recovered")
        assert told["store"] == store
        assert (data / told["kept_as"]).read_bytes() == damage
        report = await recv_until(ws, lambda f: f["type"] == "diagnostics_report")
        [row] = [c for c in report["checks"] if c["name"] == f"store:{store}"]
        assert told["kept_as"] in row["detail"] and row["detail"].startswith(name)
        if name == "folder_trust.yaml":
            await ask(ws, {"type": "attach", "session_id": "s1", "from_seq": 1})
        reply = await ask(ws, change, answer)
        # Opening the chat told its boundary too, maybe before the decision was saved.
        await eventually((data / name).exists)
        assert reply["type"] == answer, reply
    assert _copy(data / name) == damage
    assert (data / name).read_bytes() != damage
    await fleet.stop(daemon)

    # The new file is good, so the next start, another process, has nothing to tell.
    monkeypatch.setattr(store_recovery, "_KEPT", [])
    again = await fleet.start(data)
    async with window(again) as ws:
        await ws.send(json.dumps({"type": "list_sessions"}))
        seen = await recv_until(ws, lambda f: f["type"] in ("store_recovered", "session_list"))
    assert seen["type"] == "session_list", seen


@pytest.mark.parametrize("damage", [NOT_TEXT, BROKEN, ANOTHER_SHAPE])
@pytest.mark.parametrize("name", ["device-trust.yaml", "mcp-origins.yaml"])
async def test_a_damaged_file_about_devices_is_kept_and_told(
    tmp_path: Path, fleet: Fleet, name: str, damage: bytes
) -> None:
    """TD-5606: at the start, and one damaged later before the next save."""
    data = tmp_path / "data"
    data.mkdir()
    (data / name).write_bytes(damage)
    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        told = await ask(ws, {"type": "run_diagnostics"}, "store_recovered")
        assert told["store"] == "setting"
    assert _copy(data / name) == damage

    later = b"7"
    (data / name).write_bytes(later)
    if name == "device-trust.yaml":
        device_trust.save(data, {})
    else:
        phone_permissions.save_origins(data, {})
    assert later in {path.read_bytes() for path in data.glob(f"{name}.damaged-*")}


def test_a_permission_file_that_can_be_read_is_not_set_aside(tmp_path: Path) -> None:
    """Nor one of a newer version, whose shape this one does not know."""
    for name, holds in (("phone-permissions.yaml", "grants"), ("device-trust.yaml", "devices")):
        for good in ("", "version: 1\n", f"version: 1\n{holds}:\n", "version: 2\nnew: [1]\n"):
            (tmp_path / name).write_text(good, encoding="utf-8")
            phone_permissions.keep_if_damaged(tmp_path / name, holds)
            assert [path.name for path in tmp_path.iterdir()] == [name]
        (tmp_path / name).unlink()


async def test_a_file_found_damaged_while_it_runs_is_told_to_every_window(
    tmp_path: Path, fleet: Fleet
) -> None:
    data, workspace = tmp_path / "data", tmp_path / "ws"
    persist = await _a_chat(data, workspace)
    chat = persist.dir_for("s1")
    for name in ("queued.json", "artifacts.json"):
        (chat / name).write_bytes(NOT_TEXT)
    (workspace / "notes.txt").write_text("notes")
    pins_file(workspace).parent.mkdir(parents=True)
    pins_file(workspace).write_bytes(NOT_TEXT)

    daemon = await fleet.start(data)
    async with window(daemon, ["replay_done"]) as ws, window(daemon) as other:
        await ask(ws, {"type": "attach", "session_id": "s1", "from_seq": 1}, "replay_done")
        await ask(ws, {"type": "list_artifacts", "session_id": "s1"}, "artifact_list")
        add = {"type": "add_pin", "workspace_path": str(workspace), "path": "notes.txt"}
        await ask(ws, add)
        await ask(ws, {"type": "list_sessions"}, "session_list")
        found = {}
        for _ in range(3):
            told = await recv_until(other, lambda f: f["type"] == "store_recovered")
            found[told["store"]] = told["kept_as"]
    assert sorted(found) == ["chat_files", "project_pins", "queue"]
    # In the data folder it is named from there, in a project by its whole path.
    for store in ("chat_files", "queue"):
        assert (data / found[store]).read_bytes() == NOT_TEXT
    assert found["project_pins"].startswith(str(pins_file(workspace)))
    assert _copy(pins_file(workspace)) == NOT_TEXT
    assert [p.path for p in load_pins(workspace)] == ["notes.txt"]


async def test_what_was_kept_before_the_engine_began_is_no_news(
    tmp_path: Path, fleet: Fleet
) -> None:
    """Its first answer began a task that told it to nobody."""
    store_recovery.note_kept(tmp_path / "stars.yaml.corrupt", "stars")
    daemon = await fleet.start(tmp_path / "d")
    before = list(daemon._tasks)
    await daemon._handle_message(json.dumps({"type": "list_sessions"}), None)
    assert daemon._tasks == before


def test_the_files_of_a_damaged_index_stay_after_the_next_start(tmp_path: Path) -> None:
    """The next start removes files that no index names, and the new index names none of these."""
    persist = SessionPersist(tmp_path)
    persist.prepare("s1")
    sent = persist.dir_for("s1") / "artifacts" / ("a" * 32) / "photo.png"
    sent.parent.mkdir(parents=True)
    sent.write_bytes(b"picture")
    index = persist.dir_for("s1") / "artifacts.json"
    index.write_bytes(NOT_TEXT)
    ArtifactStore(persist).record(
        "s1", title="Page", mime="text/html", content=b"<p>", workspace=tmp_path
    )
    assert _copy(index) == NOT_TEXT
    ArtifactStore(persist).list_records("s1", tmp_path)
    assert sent.read_bytes() == b"picture"


def test_damaged_templates_are_told_when_a_new_one_is_saved(tmp_path: Path) -> None:
    path = templates_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(NOT_TEXT)
    assert list_templates(tmp_path) is not None
    save_template(
        tmp_path,
        TemplateDraft(name="Morning", instruction="Read the mail", cadence="weekdays at 7:45"),
        {},
    )
    assert _copy(path, "unread") == NOT_TEXT
    [row] = kept_files(tmp_path, ())
    assert (row.store, (tmp_path / row.kept_as).read_bytes()) == ("templates", NOT_TEXT)


async def test_a_damaged_key_for_phones_is_kept_when_a_new_one_is_made(tmp_path: Path) -> None:
    (tmp_path / REMOTE_TOKEN_FILE).write_bytes(NOT_TEXT)
    server = WebSocketServer(tmp_path, is_remote_connection=lambda _ws: False)
    await server.start()
    try:
        assert _copy(tmp_path / REMOTE_TOKEN_FILE) == NOT_TEXT
        assert server.remote_token is not None
    finally:
        await server.stop()
    assert [row.store for row in kept_files(tmp_path, ())] == ["phone_key"]


def _shown_again(data: Path) -> None:
    assert load_shown(data) is False
    mark_shown(data)


def _another_grok(data: Path) -> None:
    chat: Any = SimpleNamespace(persist_dir=data)
    assert _load_grok_session_id(chat) is None


@pytest.mark.parametrize(
    ("name", "use"), [(FLAG_NAME, _shown_again), ("grok_session_id", _another_grok)]
)
def test_a_file_with_one_word_is_kept_too(
    tmp_path: Path, name: str, use: Callable[[Path], None]
) -> None:
    (tmp_path / name).write_bytes(NOT_TEXT)
    use(tmp_path)
    assert _copy(tmp_path / name) == NOT_TEXT


def test_a_trust_file_damaged_later_is_kept_by_the_next_save(tmp_path: Path) -> None:
    store = FolderTrustStore(tmp_path)
    store.decide(tmp_path / "one", True)
    store.path.write_bytes(NOT_TEXT)
    # Reading alone moves nothing: another chat may be saving a good file.
    assert store._load() == {} and store.path.read_bytes() == NOT_TEXT
    store.decide(tmp_path / "two", True)
    assert _copy(store.path) == NOT_TEXT
    assert [Path(folder).name for folder in store._load()] == ["two"]


def test_an_empty_or_a_missing_file_is_no_damage(tmp_path: Path) -> None:
    assert load_session_stars(tmp_path) == []
    (tmp_path / "session_stars.yaml").write_text("", encoding="utf-8")
    assert load_session_stars(tmp_path) == []
    FolderTrustStore(tmp_path).keep_damaged()
    assert [p.name for p in tmp_path.iterdir()] == ["session_stars.yaml"]
    assert kept_files(tmp_path, ()) == []


def test_in_a_newer_versions_folder_the_damaged_file_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "session_stars.yaml"
    path.write_bytes(NOT_TEXT)
    monkeypatch.setattr(data_version, "_read_only", data_version.NewerData(99, "9.9.9"))
    assert load_session_stars(tmp_path) == []
    save_session_stars(tmp_path, ["s1"])
    assert [p.name for p in tmp_path.iterdir()] == ["session_stars.yaml"]
    assert path.read_bytes() == NOT_TEXT
    assert [row.kept_as for row in kept_files(tmp_path, ())] == ["session_stars.yaml"]


@pytest.mark.parametrize(
    ("name", "store"), [("remote-devices.yaml", "phones"), ("computers.yaml", "computers")]
)
async def test_the_paired_phones_and_computers_that_are_lost_are_told(
    tmp_path: Path, fleet: Fleet, name: str, store: str
) -> None:
    """TD-5574: they had to be paired again, and nothing said why."""
    data = tmp_path / "data"
    await _a_chat(data, tmp_path / "ws")
    (data / name).write_bytes(BROKEN)
    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        told = await ask(ws, {"type": "run_diagnostics"}, "store_recovered")
        assert told["store"] == store
        assert (data / told["kept_as"]).read_bytes() == BROKEN
        report = await recv_until(ws, lambda f: f["type"] == "diagnostics_report")
        [row] = [c for c in report["checks"] if c["name"] == f"store:{store}"]
        assert row["detail"].startswith(name) and told["kept_as"] in row["detail"]


async def test_what_a_run_without_a_window_found_is_told_by_the_next(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-5574: a scheduled job's start found the damage, and nobody ever heard of it."""
    data = tmp_path / "data"
    await _a_chat(data, tmp_path / "ws")
    (data / "session_stars.yaml").write_bytes(BROKEN)

    async def seen(daemon: Any, features: list[str] | None = None) -> list[str]:
        async with window(daemon, features) as ws:
            await ws.send(json.dumps({"type": "list_sessions"}))
            stores = []
            while (frame := await recv_until(ws, lambda _: True))["type"] != "session_list":
                if frame["type"] == "store_recovered":
                    stores.append(frame["store"])
            return stores

    async def next_run(daemon: Any) -> Any:
        await fleet.stop(daemon)
        monkeypatch.setattr(store_recovery, "_KEPT", [])  # another process
        return await fleet.start(data)

    daemon = await next_run(await fleet.start(data))
    assert await seen(daemon) == ["stars"]  # `tst` reads past it: it is no window
    daemon = await next_run(daemon)
    assert await seen(daemon, ["history"]) == ["stars"]

    # Found after that window went: the next run says it, and not the old one again.
    (data / "sessions" / "s1" / "queued.json").write_bytes(BROKEN)
    store_recovery.note_kept(data / "sessions" / "s1" / "queued.json", "queue")
    await seen(daemon)
    await eventually((data / store_recovery.UNTOLD_FILE).exists)
    daemon = await next_run(daemon)
    assert await seen(daemon, ["history"]) == ["queue"]
    daemon = await next_run(daemon)
    assert await seen(daemon, ["history"]) == []
    assert not (data / store_recovery.UNTOLD_FILE).exists()


def test_an_untold_file_that_cannot_be_read_stops_nothing(tmp_path: Path) -> None:
    for damage in (NOT_TEXT, BROKEN, b"3", b'[{"store": "stars"}]'):
        (tmp_path / store_recovery.UNTOLD_FILE).write_bytes(damage)
        assert store_recovery.load_untold(tmp_path) == []


@pytest.mark.skipif(sys.platform == "win32", reason="no such rights there")
def test_the_copy_of_a_store_is_closed_before_anything_is_in_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-5608: a stop between the copy and its rights left the chats' list open to others."""
    store = tmp_path / "sessions.json"
    store.write_text("{}")
    store.chmod(0o644)
    left = tmp_path / ".sessions.json.bak.tmp"
    left.write_text("of a stop with an earlier version")
    left.chmod(0o644)
    copy, seen = shutil.copyfile, []

    def look(source: Path, target: Path) -> Path:
        seen.append((Path(target).stat().st_mode & 0o777, Path(target).read_text()))
        return copy(source, target)

    monkeypatch.setattr(shutil, "copyfile", look)
    store_recovery.keep_backup(store)
    assert seen == [(0o600, "")]
    kept = store_recovery.backup_path(store)
    assert (kept.read_text(), kept.stat().st_mode & 0o777) == ("{}", 0o600)
    assert not left.exists()
