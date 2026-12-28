"""TD-5568: a file whose bytes are no text never stops the app.

Damage that still reads as text (a file cut short, broken YAML) was handled in
every loader, but bytes that are not UTF-8, as a full disk or a failed copy
leaves them, raised past it: the engine did not start, or no chat opened.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import Fleet, ask, window
from tests.test_damaged_stores import ROWS, _folder
from tstd.background_checks import background_checks_on
from tstd.boundary_config import load_workspace_boundary
from tstd.config import ConfigError, default_config_yaml, load_config
from tstd.config_recovery import last_good_path, load_with_recovery
from tstd.context_pins import load_pins, pins_file
from tstd.coworker import load_coworker
from tstd.cu_indicators import CuIndicatorPrefs, load_cu_indicators
from tstd.cu_policy import load_cu_policy
from tstd.desktop.permissions import flag_path, load_shown
from tstd.folder_trust import FolderTrustStore
from tstd.memory_pref import load_global_memory
from tstd.policy import load_approved_imports, load_policy, load_skip_all
from tstd.protocol import UserTurn
from tstd.provider import ChatMessage
from tstd.remote_attach import DEFAULT_REMOTE_BIND, load_remote_attach
from tstd.remote_auth import REMOTE_TOKEN_FILE, read_remote_token_file
from tstd.scheduler.store import jobs_path, list_jobs, recovery
from tstd.session_persist import SessionPersist
from tstd.session_stars import load_session_stars
from tstd.session_store import SessionStore
from tstd.voice import load_voice
from tstd.workspace_pins import load_workspace_pins

NOT_TEXT = b"\xff\xfe\x00 no text \x80"


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    made = Fleet(monkeypatch)
    try:
        yield made
    finally:
        await made.close()


@pytest.mark.parametrize(
    "name",
    [
        "sessions.json",
        "session_stars.yaml",
        "workspace_pins.yaml",
        "remote-attach.yaml",
        "cu-indicators.yaml",
        "coworker.yaml",
        "memory.yaml",
        "approvals.yaml",
        "config.yaml",
        "folder_trust.yaml",
        "voice.yaml",
        "scheduler/jobs.json",
    ],
)
async def test_the_engine_starts_and_opens_the_chat(
    tmp_path: Path, fleet: Fleet, name: str
) -> None:
    data = tmp_path / "data"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    persist = SessionPersist(data)
    persist.append_event("s1", UserTurn(session_id="s1", turn_id="t1", content="hello", seq=1))
    persist.save_conversation("s1", [ChatMessage(role="user", content="hello")])
    store = SessionStore(data)
    await store.upsert("s1", str(workspace), "idle")
    await store.flush()
    path = data / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(NOT_TEXT)

    daemon = await fleet.start(data)
    async with window(daemon, ["replay_done"]) as ws:
        listed = await ask(ws, {"type": "list_sessions"}, "session_list")
        assert [row["session_id"] for row in listed["sessions"]] == ["s1"]
        opened = await ask(ws, {"type": "attach", "session_id": "s1", "from_seq": 1}, "replay_done")
        assert opened["type"] == "replay_done", opened
        # What every window asks for before it shows anything.
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
        assert state["type"] == "setup_state", state


async def test_a_setting_that_cannot_be_saved_says_why(tmp_path: Path, fleet: Fleet) -> None:
    daemon = await fleet.start(tmp_path / "data")
    daemon.config_path.write_bytes(NOT_TEXT)
    async with window(daemon) as ws:
        told = await ask(ws, {"type": "set_engine", "kind": "grok"}, "error")
    assert (told["code"], "config.yaml" in told["message"]) == ("bad_request", True), told
    assert daemon.config_path.read_bytes() == NOT_TEXT


@pytest.mark.parametrize("name", ["conversation.json", "queued.json", "artifacts.json"])
async def test_a_chat_with_a_file_that_is_no_text_opens(
    tmp_path: Path, fleet: Fleet, name: str
) -> None:
    data = tmp_path / "data"
    persist = SessionPersist(data)
    persist.append_event("s1", UserTurn(session_id="s1", turn_id="t1", content="hello", seq=1))
    persist.save_conversation("s1", [ChatMessage(role="user", content="hello")])
    store = SessionStore(data)
    await store.upsert("s1", str(tmp_path), "idle")
    await store.flush()
    (persist.dir_for("s1") / name).write_bytes(NOT_TEXT)

    daemon = await fleet.start(data)
    async with window(daemon, ["replay_done"]) as ws:
        opened = await ask(ws, {"type": "attach", "session_id": "s1", "from_seq": 1}, "replay_done")
        assert opened["type"] == "replay_done", opened


def test_a_list_that_is_no_text_is_read_back_from_its_backup(tmp_path: Path) -> None:
    (tmp_path / "sessions.json").write_bytes(NOT_TEXT)
    (tmp_path / "sessions.json.bak").write_bytes(NOT_TEXT)
    _folder(tmp_path, "s1", "/ws/one", "Fix the login page")
    store = SessionStore(tmp_path)
    assert [r.session_id for r in store.records()] == [ROWS[0]["session_id"]]
    [kept] = tmp_path.glob("sessions.json.damaged-*")
    assert kept.read_bytes() == NOT_TEXT


def test_jobs_that_are_no_text_are_kept_and_said(tmp_path: Path) -> None:
    path = jobs_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(NOT_TEXT)
    assert list_jobs(tmp_path) == []
    assert recovery(tmp_path) is not None
    [kept] = path.parent.glob("jobs.json.damaged-*")
    assert kept.read_bytes() == NOT_TEXT


def test_settings_that_are_no_text_run_on_the_last_good_copy(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(default_config_yaml(), encoding="utf-8")
    load_with_recovery(load_config, path)
    path.write_bytes(NOT_TEXT)
    _, trouble = load_with_recovery(load_config, path)
    assert trouble is not None and trouble.running_on == "last_good"
    last_good_path(path).write_bytes(NOT_TEXT)
    _, trouble = load_with_recovery(load_config, path)
    assert trouble is not None and trouble.running_on == "defaults"


@pytest.mark.parametrize(
    ("name", "load", "expected"),
    [
        ("session_stars.yaml", load_session_stars, []),
        ("workspace_pins.yaml", load_workspace_pins, []),
        ("remote-attach.yaml", load_remote_attach, (False, DEFAULT_REMOTE_BIND)),
        ("cu-indicators.yaml", load_cu_indicators, CuIndicatorPrefs()),
        ("coworker.yaml", load_coworker, True),
        ("memory.yaml", load_global_memory, False),
        ("approvals.yaml", load_skip_all, False),
        ("voice.yaml", load_voice, False),
        ("update.yaml", background_checks_on, True),
        ("folder_trust.yaml", lambda data: FolderTrustStore(data)._load(), {}),
        (flag_path(".").name, load_shown, False),
    ],
)
def test_a_switch_that_is_no_text_reads_as_a_damaged_one_does(
    tmp_path: Path, name: str, load: Callable[[Path], Any], expected: object
) -> None:
    (tmp_path / name).write_text("[unclosed", encoding="utf-8")
    assert load(tmp_path) == expected
    (tmp_path / name).write_bytes(NOT_TEXT)
    assert load(tmp_path) == expected


def test_a_remote_code_that_is_no_text_is_none(tmp_path: Path) -> None:
    (tmp_path / REMOTE_TOKEN_FILE).write_bytes(NOT_TEXT)
    assert read_remote_token_file(tmp_path) is None


def test_a_projects_file_that_is_no_text_is_said_by_name(tmp_path: Path) -> None:
    config = tmp_path / ".tst" / "config.yaml"
    config.parent.mkdir()
    config.write_bytes(NOT_TEXT)
    for load in (load_policy, load_workspace_boundary, load_approved_imports):
        with pytest.raises(ConfigError, match=r"config\.yaml"):
            load(tmp_path)
    pins_file(tmp_path).parent.mkdir(exist_ok=True)
    pins_file(tmp_path).write_bytes(NOT_TEXT)
    assert load_pins(tmp_path) == []


def test_a_damaged_computer_use_policy_stays_the_safe_one(tmp_path: Path) -> None:
    broken, no_text = tmp_path / "a.yaml", tmp_path / "b.yaml"
    broken.write_text("[unclosed", encoding="utf-8")
    no_text.write_bytes(NOT_TEXT)
    assert load_cu_policy(no_text) == load_cu_policy(broken)
