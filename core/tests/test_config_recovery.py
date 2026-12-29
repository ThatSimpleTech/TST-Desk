"""A config.yaml that no longer loads never stops the start (SETMODEL-04).

Never touches the live config: every test works in tmp_path.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.machine_helpers import Fleet, ask, recv_until, window
from tests.platform_helpers import skip_posix_file_modes
from tstd import data_version
from tstd.config import ConfigError, McpConfig, default_config_yaml, load_config
from tstd.config_recovery import (
    last_good_path,
    load_with_recovery,
    restore_last_good,
    was_put_back,
)
from tstd.config_write import write_config

GOOD = default_config_yaml()
BROKEN = GOOD + "\nsession: [unclosed\n"


def _config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_good_load_keeps_a_last_good_copy(tmp_path: Path) -> None:
    path = _config(tmp_path, GOOD)
    _, trouble = load_with_recovery(load_config, path)
    assert trouble is None
    assert last_good_path(path).read_text(encoding="utf-8") == GOOD


@skip_posix_file_modes
@pytest.mark.parametrize("text", [GOOD, BROKEN])
def test_a_file_an_earlier_version_left_open_is_closed_at_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """TD-5606: until the first change in Settings the others on the computer could read it."""
    path = _config(tmp_path, text)
    path.chmod(0o644)
    with monkeypatch.context() as newer_folder:
        newer_folder.setattr(data_version, "_read_only", data_version.NewerData(99, "9.9.9"))
        load_with_recovery(load_config, path)
    assert path.stat().st_mode & 0o777 == 0o644, "a newer version's folder is left as it is"
    load_with_recovery(load_config, path)
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.read_text(encoding="utf-8") == text


def test_a_write_that_lands_updates_the_copy(tmp_path: Path) -> None:
    path = _config(tmp_path, GOOD)
    changed = GOOD + "\n# a comment the user added\n"
    write_config(path, changed)
    assert last_good_path(path).read_text(encoding="utf-8") == changed


@pytest.mark.parametrize("text", [BROKEN, ""])
def test_a_broken_file_runs_on_the_last_good_copy_and_is_left_alone(
    tmp_path: Path, text: str
) -> None:
    path = _config(tmp_path, GOOD)
    load_with_recovery(load_config, path)
    path.write_text(text, encoding="utf-8")
    config, trouble = load_with_recovery(load_config, path)
    assert trouble is not None and trouble.running_on == "last_good" and trouble.error
    assert config is not None
    assert path.read_text(encoding="utf-8") == text  # untouched
    assert last_good_path(path).read_text(encoding="utf-8") == GOOD


def test_with_no_copy_it_runs_on_the_shipped_defaults(tmp_path: Path) -> None:
    path = _config(tmp_path, BROKEN)
    _, trouble = load_with_recovery(load_config, path)
    assert trouble is not None and trouble.running_on == "defaults"
    assert not last_good_path(path).exists()


def test_restore_puts_the_copy_back_and_keeps_the_broken_file(tmp_path: Path) -> None:
    path = _config(tmp_path, GOOD)
    load_with_recovery(load_config, path)
    path.write_text(BROKEN, encoding="utf-8")
    kept = restore_last_good(path)
    assert kept is not None and kept.startswith("config.yaml.damaged-")
    assert (tmp_path / kept).read_text(encoding="utf-8") == BROKEN
    assert path.read_text(encoding="utf-8") == GOOD
    assert restore_last_good(tmp_path / "other.yaml") is None


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    made = Fleet(monkeypatch)
    try:
        yield made
    finally:
        await made.close()


async def test_the_daemon_starts_says_why_and_restores(tmp_path: Path, fleet: Fleet) -> None:
    data = tmp_path / "d"
    data.mkdir()
    path = _config(data, GOOD)
    load_with_recovery(load_config, path)
    path.write_text(BROKEN, encoding="utf-8")
    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
        assert state["config_running_on"] == "last_good"
        assert state["config_error"]
        restored = await ask(ws, {"type": "restore_last_good_config"}, "setup_state")
    assert restored["config_error"] is None
    assert path.read_text(encoding="utf-8") == GOOD
    assert list(data.glob("config.yaml.damaged-*"))


# ── An edit made outside the app while it runs (TD-5536) ──────────────────


async def _open_page(ws: Any, reply: str = "config_editor") -> tuple[dict[str, Any], list[Any]]:
    """Open Settings → Configuration: its reply, and every ``setup_state`` before it."""
    await ws.send(json.dumps({"type": "get_config_editor"}))
    states = []
    async with asyncio.timeout(10):
        while True:
            event = json.loads(await ws.recv())
            if event["type"] == "setup_state":
                states.append(event)
            elif event["type"] == reply:
                return event, states


async def test_a_restore_sends_the_page_again(tmp_path: Path, fleet: Fleet) -> None:
    data = tmp_path / "d"
    data.mkdir()
    path = _config(data, GOOD)
    load_with_recovery(load_config, path)
    path.write_text(BROKEN, encoding="utf-8")
    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        refused, _ = await _open_page(ws, "error")
        assert refused["code"] == "config_invalid"
        view = await ask(ws, {"type": "restore_last_good_config"}, "config_editor")
    assert view["values"]["search"]["max_results"] == daemon.config.search.max_results
    assert view["defs"], "the page never had its schema: it opened on a broken file"


async def test_an_outside_edit_is_in_use_once_the_page_opens(tmp_path: Path, fleet: Fleet) -> None:
    daemon = await fleet.start(tmp_path / "a")
    path = daemon.config_path
    async with window(daemon) as ws, window(daemon) as other:
        first, _ = await _open_page(ws)
        assert first["loaded_changes"] is False
        # The app's own edit is not somebody else's.
        own = {"type": "set_config_value", "path": ["workflow", "max_parallel"], "value": 5}
        assert (await ask(ws, own, "config_editor"))["loaded_changes"] is False
        again, _ = await _open_page(ws)
        assert again["loaded_changes"] is False

        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("  max_parallel: 5\n", "  max_parallel: 7\n"), "utf-8")
        view, _ = await _open_page(ws)
        assert view["loaded_changes"] is True
        assert view["values"]["workflow"]["max_parallel"] == 7
        assert daemon.config.workflow.max_parallel == 7
        await recv_until(other, lambda e: e["type"] == "setup_state")
        assert (await _open_page(ws))[0]["loaded_changes"] is False
    assert last_good_path(path).read_bytes() == path.read_bytes()


async def test_a_default_picked_in_the_app_is_no_outside_edit(tmp_path: Path, fleet: Fleet) -> None:
    daemon = await fleet.start(tmp_path / "a")
    path = daemon.config_path
    one, two = [n for n in daemon.config.presets if n != daemon.config.active_preset][:2]
    async with window(daemon) as ws:
        await _open_page(ws)
        await ask(ws, {"type": "set_preset", "name": one}, "setup_state")
        assert (await _open_page(ws))[0]["loaded_changes"] is False

        # An edit made outside just before still shows.
        text = path.read_text(encoding="utf-8")
        path.write_text(f"{text}\n# a note\n", encoding="utf-8")
        await ask(ws, {"type": "set_preset", "name": two}, "setup_state")
        assert (await _open_page(ws))[0]["loaded_changes"] is True
    assert daemon.config.active_preset == two


async def test_a_broken_outside_edit_keeps_the_running_config_and_says_so(
    tmp_path: Path, fleet: Fleet
) -> None:
    daemon = await fleet.start(tmp_path / "a")
    path = daemon.config_path
    async with window(daemon) as ws:
        await _open_page(ws)
        own = {"type": "set_config_value", "path": ["workflow", "max_parallel"], "value": 5}
        await ask(ws, own, "config_editor")
        good = path.read_text(encoding="utf-8")
        path.write_text(BROKEN, encoding="utf-8")
        refused, states = await _open_page(ws, "error")
        assert refused["code"] == "config_invalid"
        assert states[-1]["config_running_on"] == "last_good" and states[-1]["config_error"]
        assert daemon.config.workflow.max_parallel == 5
        assert path.read_text(encoding="utf-8") == BROKEN, "the person's file is left alone"

        # What Restore puts back is what the app runs on, the page's own edit included.
        await ask(ws, {"type": "restore_last_good_config"}, "config_editor")
        assert path.read_text(encoding="utf-8") == good

        # Mended by hand instead: the page opens on it, and the trouble is over.
        path.write_text(BROKEN, encoding="utf-8")
        await _open_page(ws, "error")
        path.write_text(good.replace("max_parallel: 5", "max_parallel: 6"), encoding="utf-8")
        assert (await _open_page(ws))[0]["loaded_changes"] is True
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
        assert state["config_error"] is None
        assert daemon.config.workflow.max_parallel == 6


async def test_a_file_that_is_gone_keeps_the_running_config(tmp_path: Path, fleet: Fleet) -> None:
    daemon = await fleet.start(tmp_path / "a")
    path = daemon.config_path
    async with window(daemon) as ws:
        await _open_page(ws)
        good = path.read_bytes()
        path.unlink()
        refused, states = await _open_page(ws, "error")
        assert refused["code"] == "config_invalid" and "missing" in refused["message"]
        assert states[-1]["config_running_on"] == "last_good"
        await ask(ws, {"type": "restore_last_good_config"}, "config_editor")
    assert path.read_bytes() == good


async def test_the_model_named_in_an_outside_edit_is_the_one_in_use(
    tmp_path: Path, fleet: Fleet
) -> None:
    daemon = await fleet.start(tmp_path / "a")
    path = daemon.config_path
    other = next(n for n in daemon.config.presets if n != daemon.config.active_preset)
    async with window(daemon) as ws:
        await _open_page(ws)
        text = path.read_text(encoding="utf-8")
        assert "\nactive_preset:" not in text
        path.write_text(f"{text}\nactive_preset: {other}\n", encoding="utf-8")
        assert (await _open_page(ws))[0]["loaded_changes"] is True
    assert daemon.config.active_preset == other


# ── The file goes away, or was changed outside, and then a setting is saved ──

_SAVES: list[dict[str, Any]] = [
    {"type": "set_voice", "enabled": True},
    {"type": "set_engine", "kind": "native"},
    {"type": "set_credential", "credential": "work", "name": "Work"},
    {"type": "set_tier_context_window", "preset": "P", "tier": "worker", "context_window": 90_000},
    {"type": "set_email_notify", "enabled": True, "method": "smtp", "host": "mail.test"},
    {"type": "set_mcp_server", "id": "notes", "transport": "stdio", "command": ["notes"]},
    {"type": "delete_mcp_server", "id": "notes"},
    {"type": "set_brain_every_message", "preset": "P", "on": True},
    {
        "type": "set_judgments",
        "verification": True,
        "semantic_breaker": True,
        "candidate_selection": False,
    },
    {"type": "set_tier_credential", "preset": "P", "tier": "worker"},
    {"type": "set_tier_slug", "preset": "P", "tier": "worker", "slug": "vendor/other"},
    {"type": "set_prompt_cache", "preset": "P", "tier": "worker", "on": False},
    {"type": "set_preset_label", "name": "P", "label": "Mine"},
    {"type": "duplicate_preset", "source": "P", "label": "Copy"},
    {"type": "switch_preset", "name": "P", "make_default": True},
    {"type": "set_preset", "name": "P"},
    {"type": "refresh_model_cards", "preset": "P"},
    {"type": "set_config_value", "path": ["search", "max_results"], "value": 7},
]


def _save(message: dict[str, Any], daemon: Any) -> dict[str, Any]:
    """*message*, on the preset the daemon has."""
    return {k: daemon.config.active_preset if v == "P" else v for k, v in message.items()}


@pytest.mark.parametrize("message", _SAVES, ids=lambda m: m["type"])
async def test_a_setting_saved_after_the_file_went_away_writes_no_defaults(
    message: dict[str, Any], tmp_path: Path, fleet: Fleet
) -> None:
    daemon = await fleet.start(tmp_path / "a")
    path = daemon.config_path
    path.write_text(path.read_text(encoding="utf-8") + "\n# mine\n", encoding="utf-8")
    async with window(daemon) as ws:
        await _open_page(ws)
        before, copy = daemon.config, last_good_path(path).read_text(encoding="utf-8")
        assert "# mine" in copy
        path.unlink()
        await ws.send(json.dumps(_save(message, daemon)))
        # Answered, and the connection stands.
        await ws.send(json.dumps({"type": "get_config_editor"}))
        page = await recv_until(ws, lambda e: e.get("in_reply_to") == "get_config_editor")
        assert (page["type"], page["message"]) == ("error", "config.yaml is missing")
        assert not path.exists(), "the shipped defaults took the file's place"
        assert last_good_path(path).read_text(encoding="utf-8") == copy
        assert daemon.config.presets == before.presets
        await ask(ws, {"type": "restore_last_good_config"}, "config_editor")
    assert "# mine" in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("message", _SAVES, ids=lambda m: m["type"])
async def test_a_setting_saved_after_a_broken_file_was_deleted_keeps_the_copy(
    message: dict[str, Any], tmp_path: Path, fleet: Fleet
) -> None:
    # The file never loaded in this run: the settings in use are the copy's.
    data = tmp_path / "a"
    data.mkdir()
    path = _config(data, BROKEN)
    mine = GOOD + "\n# mine\n"
    last_good_path(path).write_text(mine, encoding="utf-8")
    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        path.unlink()
        await ws.send(json.dumps(_save(message, daemon)))
        await ws.send(json.dumps({"type": "get_config_editor"}))
        page = await recv_until(
            ws,
            lambda e: e["type"] == "config_editor" or e.get("in_reply_to") == "get_config_editor",
        )
        assert last_good_path(path).read_text(encoding="utf-8") == mine
        assert not path.exists(), "the shipped defaults took the file's place"
        assert (page["type"], page.get("message")) == ("error", "config.yaml is missing")
        await ask(ws, {"type": "restore_last_good_config"}, "config_editor")
    assert path.read_text(encoding="utf-8") == mine


def test_a_file_missing_at_start_is_made_anew_from_the_good_copy(tmp_path: Path) -> None:
    """TD-5542: the shipped defaults took its place, and then the copy's."""
    path = tmp_path / "config.yaml"
    mine = GOOD + "\n# mine\n"
    last_good_path(path).write_text(mine, encoding="utf-8")
    _, trouble = load_with_recovery(load_config, path)
    assert trouble is None
    assert path.read_text(encoding="utf-8") == mine
    assert last_good_path(path).read_text(encoding="utf-8") == mine
    assert was_put_back(path)


def test_a_good_copy_that_does_not_load_is_kept_aside(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    last_good_path(path).write_text(BROKEN, encoding="utf-8")
    config, _ = load_with_recovery(load_config, path)
    assert config.presets and not was_put_back(path)
    (kept,) = tmp_path.glob("config.yaml.last-good.damaged-*")
    assert kept.read_text(encoding="utf-8") == BROKEN


async def test_the_window_is_told_that_the_copy_was_put_back(tmp_path: Path, fleet: Fleet) -> None:
    data = tmp_path / "a"
    data.mkdir()
    mine = GOOD + "\n# mine\n"
    last_good_path(data / "config.yaml").write_text(mine, encoding="utf-8")
    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
        assert state["config_put_back"] is True and state["config_error"] is None
    other = await fleet.start(tmp_path / "b")
    async with window(other) as ws:
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
        assert state["config_put_back"] is False


def test_a_file_never_loaded_is_still_made_from_the_defaults(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    assert load_config(path).presets
    path.unlink()
    with pytest.raises(ConfigError, match="missing"):
        load_config(path)


async def test_a_model_changed_outside_counts_when_a_setting_is_saved_next(
    tmp_path: Path, fleet: Fleet
) -> None:
    daemon = await fleet.start(tmp_path / "a")
    path = daemon.config_path
    async with window(daemon) as ws:
        await _open_page(ws)
        other = next(n for n in daemon.config.presets if n != daemon.config.active_preset)
        text = path.read_text(encoding="utf-8")
        assert "\nactive_preset:" not in text
        path.write_text(f"{text}\nactive_preset: {other}\n", encoding="utf-8")
        await ask(ws, {"type": "set_voice", "enabled": False}, "setup_state")
        assert daemon.config.active_preset == other


async def test_a_value_already_changed_outside_is_loaded_when_the_page_saves_it(
    tmp_path: Path, fleet: Fleet
) -> None:
    daemon = await fleet.start(tmp_path / "a")
    path = daemon.config_path
    async with window(daemon) as ws:
        await _open_page(ws)
        edit = {"type": "set_config_value", "path": ["search", "max_results"], "value": 7}
        await ask(ws, edit, "config_editor")
        path.write_text(
            path.read_text(encoding="utf-8").replace("max_results: 7", "max_results: 9"),
            encoding="utf-8",
        )
        reply = await ask(ws, {**edit, "value": 9}, "config_editor")
        assert reply["loaded_changes"] is True
        assert daemon.config.search.max_results == 9


async def test_a_page_edit_brings_in_what_was_changed_outside(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = await fleet.start(tmp_path / "a")
    path = daemon.config_path
    reloaded: list[str] = []

    async def record(config: McpConfig) -> None:
        reloaded.append(config.tool_search.mode)

    monkeypatch.setattr(daemon._mcp, "reload", record)
    async with window(daemon) as ws:
        await _open_page(ws)
        other = next(n for n in daemon.config.presets if n != daemon.config.active_preset)
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["active_preset"] = other
        data["mcp"] = {**data["mcp"], "tool_search": {"mode": "off"}}
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        edit = {"type": "set_config_value", "path": ["search", "max_results"], "value": 7}
        reply = await ask(ws, edit, "config_editor")
        assert reply["loaded_changes"] is True
        assert (await _open_page(ws))[0]["loaded_changes"] is False
    assert daemon.config.active_preset == other
    assert daemon.config.search.max_results == 7
    assert reloaded == ["off"]


async def test_saving_the_email_settings_is_no_change_made_outside(
    tmp_path: Path, fleet: Fleet
) -> None:
    daemon = await fleet.start(tmp_path / "a")
    async with window(daemon) as ws:
        await _open_page(ws)
        form = {"type": "set_email_notify", "enabled": True, "method": "smtp", "host": "mail.test"}
        await ask(ws, form, "setup_state")
        assert "mail.test" in daemon.config_path.read_text(encoding="utf-8")
        view, _ = await _open_page(ws)
        assert view["loaded_changes"] is False


async def test_with_no_copy_to_restore_it_says_what_the_app_runs_on(
    tmp_path: Path, fleet: Fleet
) -> None:
    daemon = await fleet.start(tmp_path / "a")
    async with window(daemon) as ws:
        await _open_page(ws)
        daemon.config_path.unlink()
        last_good_path(daemon.config_path).unlink()
        await _open_page(ws, "error")
        refused = await ask(ws, {"type": "restore_last_good_config"}, "error")
    assert refused["code"] == "no_last_good_config"
    assert "shipped defaults" not in refused["message"]
