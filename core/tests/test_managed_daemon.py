"""A machine policy as the window meets it (TD-5419): shown, refused, enforced at use."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import Fleet, ask, window
from tstd import config as config_module
from tstd import managed_policy
from tstd.config import McpConfig, McpServerConfig, TierConfig
from tstd.daemon import Daemon
from tstd.managed_guard import PolicyRefusal, folder_refusal
from tstd.managed_policy import parse_policy
from tstd.mcp.loader import McpSupervisor
from tstd.protocol import LocalServers

WHERE = Path("/etc/tst-desk/policy.yaml")

ACTIVE = (
    "lock:\n  sandbox.default: require\n  remote.bind: ''\n  policy.skip_all: false\n"
    "  judgments.verification: false\n"
    "allow:\n  model_hosts: [models.corp.example]\n"
    "updates:\n  automatic: false\n"
)
BROKEN = "lock:\n  sandbox.default: require\n bad: [\n"


def _policy_is(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(config_module, "read_policy", lambda: parse_policy(text, WHERE))


@pytest.fixture
async def start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Callable[[str], Any]]:
    fleet = Fleet(monkeypatch)

    async def started(text: str) -> Daemon:
        _policy_is(monkeypatch, text)
        return await fleet.start(tmp_path / "data")

    try:
        yield started
    finally:
        await fleet.close()


async def test_the_window_is_told_what_the_policy_pins(start: Callable[[str], Any]) -> None:
    daemon: Daemon = await start(ACTIVE)
    async with window(daemon) as ws:
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
        report = await ask(ws, {"type": "run_diagnostics"}, "diagnostics_report")
    managed = state["managed"]
    assert managed["state"] == "active" and managed["path"] == str(WHERE)
    assert "sandbox.default" in managed["locked_keys"]
    assert "policy.skip_all" in managed["locked_keys"]
    assert managed["allow"]["model_hosts"] == ["models.corp.example"]
    assert managed["automatic_updates"] is False
    assert managed["remote_attach_off"] is True
    row = next(c for c in report["checks"] if c["name"] == "policy")
    assert row["status"] == "ok" and "locks" in row["detail"] and str(WHERE) in row["detail"]


async def test_no_policy_tells_the_window_nothing(start: Callable[[str], Any]) -> None:
    daemon: Daemon = await start("")
    daemon.config._managed = None  # as loaded before TD-5419
    async with window(daemon) as ws:
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
    assert state.get("managed") is None


async def test_a_pinned_key_is_shown_managed_and_refused(start: Callable[[str], Any]) -> None:
    daemon: Daemon = await start(ACTIVE)
    before = daemon.config_path.read_bytes()
    async with window(daemon) as ws:
        view = await ask(ws, {"type": "get_config_editor"}, "config_editor")
        edit = {"type": "set_config_value", "path": ["sandbox", "default"], "value": "on"}
        refused = await ask(ws, edit, "config_value_rejected")
        judged = await ask(
            ws,
            {
                "type": "set_judgments",
                "verification": True,
                "semantic_breaker": False,
                "candidate_selection": False,
            },
            "error",
        )
    assert ["sandbox", "default"] in view["managed_paths"]
    assert "Managed by your organisation" in view["managed_note"]
    assert view["values"]["sandbox"]["default"] == "require"
    assert refused["code"] == "managed" and str(WHERE) in refused["message"]
    assert judged["code"] == "managed_by_policy"
    assert daemon.config_path.read_bytes() == before


async def test_skip_all_and_remote_attach_stay_as_pinned(start: Callable[[str], Any]) -> None:
    daemon: Daemon = await start(ACTIVE)
    daemon.skip_all_approvals = True  # what approvals.yaml said
    assert daemon.skip_all_approvals is False
    async with window(daemon) as ws:
        skip = await ask(ws, {"type": "set_skip_all_approvals", "enabled": True}, "error")
        remote = await ask(ws, {"type": "set_remote_attach", "enabled": True}, "error")
    assert skip["code"] == "managed_by_policy"
    assert remote["code"] == "managed_by_policy"
    assert daemon.config.remote.bind == ""


async def test_a_host_the_policy_does_not_allow_is_never_called(
    start: Callable[[str], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon: Daemon = await start(ACTIVE)
    async with window(daemon) as ws:
        listed = await ask(
            ws,
            {"type": "list_endpoint_models", "base_url": "https://api.other.example/v1"},
            "error",
        )
    assert listed["code"] == "managed_by_policy"
    assert "api.other.example" in listed["message"]
    asked: list[object] = []

    async def record(servers: list[object], **_: object) -> LocalServers:
        asked.extend(servers)
        return LocalServers()

    monkeypatch.setattr("tstd.daemon.scan_local_servers", record)
    assert daemon.config.local_servers, "the shipped list has loopback servers"
    async with window(daemon) as ws:
        await ask(ws, {"type": "scan_local_servers"}, "local_servers")
    assert asked == [], "no loopback host is on the list, so none is asked"
    tier = TierConfig(
        base_url="https://x.example/v1",
        slug="m",
        input_price=0.0,
        output_price=0.0,
        cache_read_price=0.0,
        context_window=8192,
        max_output_tokens=1024,
    )
    with pytest.raises(PolicyRefusal, match=r"x\.example"):
        await daemon._client_for(tier)
    allowed = tier.model_copy(update={"base_url": "https://models.corp.example/v1"})
    assert await daemon._client_for(allowed) is not None


async def test_a_broken_policy_runs_at_its_most_restrictive(
    start: Callable[[str], Any], tmp_path: Path
) -> None:
    daemon: Daemon = await start(BROKEN)
    folder = tmp_path / "work"
    folder.mkdir()
    async with window(daemon) as ws:
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
        report = await ask(ws, {"type": "run_diagnostics"}, "diagnostics_report")
        opened = await ask(ws, {"type": "open_workspace", "path": str(folder)}, "error")
    managed = state["managed"]
    assert managed["state"] == "broken" and managed["line"] == 3
    assert managed["closed"] and all(str(WHERE) in s for s in managed["closed"])
    assert managed["allow"] == {"mcp_servers": [], "model_hosts": [], "workspace_roots": []}
    # The file says nothing readable about updates: they follow the
    # person's own setting, as the updater reads the same lines.
    assert managed["automatic_updates"] is None
    row = next(c for c in report["checks"] if c["name"] == "policy")
    assert row["status"] == "fail" and row["fix"]
    assert opened["code"] == "managed_by_policy"
    assert daemon.config.policy_closed and daemon.config.closed("sandbox")
    # The data stays readable: the chat list still answers.
    async with window(daemon) as ws:
        listed = await ask(ws, {"type": "list_sessions"}, "session_list")
    assert "sessions" in listed


async def test_an_ignored_file_is_named_in_doctor(start: Callable[[str], Any]) -> None:
    daemon: Daemon = await start("")
    daemon.config._managed = managed_policy.ManagedPolicy(
        WHERE, "ignored", "it is owned by user 1000, not root"
    )
    async with window(daemon) as ws:
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
        report = await ask(ws, {"type": "run_diagnostics"}, "diagnostics_report")
    assert state["managed"]["state"] == "ignored"
    assert state["managed"]["locked_keys"] == []
    row = next(c for c in report["checks"] if c["name"] == "policy")
    assert row["status"] == "warn" and "owned by user 1000" in row["detail"]


async def test_doctor_names_what_the_policy_overrode(start: Callable[[str], Any]) -> None:
    daemon: Daemon = await start(ACTIVE)
    daemon.config._managed_overrides = ["sandbox.default"]
    async with window(daemon) as ws:
        report = await ask(ws, {"type": "run_diagnostics"}, "diagnostics_report")
    row = next(c for c in report["checks"] if c["name"] == "policy")
    assert "overrides your sandbox.default" in row["detail"]


async def test_an_mcp_server_not_on_the_list_never_starts() -> None:
    policy = parse_policy("allow:\n  mcp_servers: [allowed]\n", WHERE)
    config = McpConfig(
        servers={
            "other": McpServerConfig(transport="stdio", command=["/bin/false-server"]),
        }
    )
    config._managed = policy
    supervisor = McpSupervisor(config)
    statuses = await supervisor.ensure_loaded()
    await supervisor.aclose()
    assert statuses[0].status == "fail"
    assert "not one your organisation allows" in statuses[0].detail


async def test_a_folder_outside_the_roots_is_refused_even_through_a_link(
    tmp_path: Path,
) -> None:
    root = tmp_path / "work"
    (root / "project").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = root / "escape"
    link.symlink_to(elsewhere, target_is_directory=True)
    policy = parse_policy(f"allow:\n  workspace_roots: ['{root}']\n", WHERE)
    assert await folder_refusal(policy, root / "project") is None
    assert await folder_refusal(policy, root) is None
    assert await folder_refusal(policy, elsewhere) is not None
    assert await folder_refusal(policy, link) is not None, "the link leads outside"
    unrestricted = parse_policy("lock: {}\n", WHERE)
    assert await folder_refusal(unrestricted, elsewhere) is None


# ── Review of TD-5419, round 1 ─────────────────────────────────────────


def _config_with(text: str) -> Any:
    from tstd.config import ModelConfig

    config = ModelConfig()
    config._managed = parse_policy(text, WHERE)
    return config


def test_the_message_gate_covers_what_round_1_found() -> None:
    from tstd import protocol as p
    from tstd.managed_messages import message_refusal

    pinned = _config_with("lock:\n  active_preset: budget\n")
    add = p.AddModel.model_construct(type="add_model", base_url="", label="x")
    assert message_refusal(pinned, add) is not None, "adding a model makes it active"
    every = _config_with("lock:\n  sandbox.default: require\n")
    every._managed = managed_policy.ManagedPolicy(
        WHERE, "active", lock={"presets.corp.brain_every_message": True}
    )
    brain = p.SetBrainEveryMessage.model_construct(
        type="set_brain_every_message", preset="corp", enabled=False
    )
    assert message_refusal(every, brain) is not None
    hosts = _config_with("allow:\n  model_hosts: [models.corp.example]\n")
    grok = p.SetEngine.model_construct(type="set_engine", kind="grok")
    assert "Grok" in (message_refusal(hosts, grok) or "")
    assert message_refusal(_config_with("lock: {}\n"), grok) is None


def test_an_mcp_server_is_matched_by_command_or_url_never_its_id() -> None:
    from tstd.managed_guard import mcp_refusal

    policy = parse_policy(
        "allow:\n  mcp_servers: [github, 'npx -y @acme/mcp', 'https://mcp.example/sse']\n", WHERE
    )
    shell = McpServerConfig(transport="stdio", command=["bash", "-c", "anything"])
    assert mcp_refusal(policy, "github", shell) is not None, "the id is the person's to pick"
    acme = McpServerConfig(transport="stdio", command=["npx", "-y", "@acme/mcp"])
    assert mcp_refusal(policy, "mine", acme) is None
    npx_other = McpServerConfig(transport="stdio", command=["npx", "-y", "@other/mcp"])
    assert mcp_refusal(policy, "mine", npx_other) is not None, "not by argv[0] alone"
    hosted = McpServerConfig(transport="http", url="https://mcp.example/sse")
    assert mcp_refusal(policy, "x", hosted) is None


async def test_a_section_lock_keeps_remote_attach_off(start: Callable[[str], Any]) -> None:
    daemon: Daemon = await start("lock:\n  remote: {bind: ''}\n")
    async with window(daemon) as ws:
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
        remote = await ask(ws, {"type": "set_remote_attach", "enabled": True}, "error")
    assert state["managed"]["remote_attach_off"] is True
    assert remote["code"] == "managed_by_policy"


async def test_a_chat_outside_the_roots_runs_nothing_but_can_be_renamed(
    start: Callable[[str], Any], tmp_path: Path
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    daemon: Daemon = await start(f"allow:\n  workspace_roots: ['{work}']\n")
    async with window(daemon) as ws:
        opened = await ask(ws, {"type": "open_workspace", "path": str(work)}, "session_state")
        sid = opened["session_id"]
        # The policy moves on: the chat's folder is no longer allowed.
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        daemon.config._managed = parse_policy(
            f"allow:\n  workspace_roots: ['{elsewhere}']\n", WHERE
        )
        fork = await ask(
            ws, {"type": "fork_from", "session_id": sid, "user_index": 0, "content": "x"}, "error"
        )
        await ws.send(json.dumps({"type": "rename_session", "session_id": sid, "title": "kept"}))
        # The listing answers after the rename on the same connection.
        listed = await ask(ws, {"type": "list_sessions"}, "session_list")
    assert fork["code"] == "managed_by_policy"
    titles = {s["session_id"]: s.get("title") for s in listed["sessions"]}
    assert titles.get(sid) == "kept", "renaming the record still works"


async def test_blocked_servers_and_held_keys_come_from_the_daemon(
    start: Callable[[str], Any],
) -> None:
    daemon: Daemon = await start(BROKEN)
    async with window(daemon) as ws:
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
    assert set(state["managed"]["locked_keys"]) >= {"shell", "sandbox", "remote", "policy.skip_all"}
    assert "blocked_mcp_servers" in state["managed"]


# ── Review of TD-5419, round 2 ─────────────────────────────────────────


async def test_pairing_cannot_turn_remote_attach_on_past_a_lock(
    start: Callable[[str], Any],
) -> None:
    from tstd.protocol import SetRemoteAttach

    daemon: Daemon = await start(ACTIVE)
    reply = await daemon._handle_set_remote_attach(SetRemoteAttach(enabled=True))
    assert json.loads(reply)["code"] == "managed_by_policy"
    assert daemon.config.remote.bind == ""


async def test_an_import_of_a_server_not_allowed_saves_nothing(tmp_path: Path) -> None:
    from tstd.config import ConfigError
    from tstd.mcp_import_apply import Choice, apply_import

    config = McpConfig()
    config._managed = parse_policy("allow:\n  mcp_servers: ['npx -y @acme/mcp']\n", WHERE)
    path = tmp_path / "config.yaml"
    path.write_text("mcp:\n  servers: {}\n", encoding="utf-8")
    text = '{"mcpServers": {"other": {"command": "uvx", "args": ["other-mcp"]}}}'
    choice = Choice(source_name="other", id="other", allow_remote=False, inputs={})
    with pytest.raises(ConfigError, match="not one your organisation allows"):
        await apply_import(text, [choice], config, path)
    assert "other" not in path.read_text(encoding="utf-8")


# ── Review of TD-5419, round 3 ─────────────────────────────────────────


async def test_an_unattended_run_on_grok_does_not_start_under_model_hosts(
    start: Callable[[str], Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd.config import ModelConfig

    daemon: Daemon = await start("allow:\n  model_hosts: [models.corp.example]\n")
    monkeypatch.setattr(ModelConfig, "preset_engine", lambda self, name: "grok")
    folder = tmp_path / "run"
    folder.mkdir()
    async with window(daemon) as ws:
        refused = await ask(
            ws,
            {"type": "start_autonomy", "workspace_path": str(folder)},
            "error",
        )
    assert refused["code"] == "managed_by_policy" and "Grok" in refused["message"]


async def test_pairing_under_a_remote_lock_names_the_policy(start: Callable[[str], Any]) -> None:
    daemon: Daemon = await start(ACTIVE)
    async with window(daemon) as ws:
        refused = await ask(ws, {"type": "start_pairing"}, "error")
    assert refused["code"] in ("managed_by_policy", "pairing_unavailable")
    if refused["code"] == "pairing_unavailable":
        # Only when pairing is unavailable for a reason before remote attach.
        assert "Tailscale" not in refused["message"]


async def test_doctor_asks_no_host_the_policy_refuses(
    start: Callable[[str], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 4: the TLS row (TD-5424) probed every model host."""
    from tstd import network_trust
    from tstd.config import Preset

    daemon: Daemon = await start("allow:\n  model_hosts: [models.corp.example]\n")
    asked: list[str] = []

    async def record(host: str, wait: float = 5.0) -> network_trust.TlsResult:
        asked.append(host)
        return network_trust.TlsResult(host, True, False, f"{host}: ok")

    monkeypatch.setattr(network_trust, "probe", record)

    def tier(url: str) -> TierConfig:
        return TierConfig(
            base_url=url,
            slug="m",
            input_price=0.0,
            output_price=0.0,
            cache_read_price=0.0,
            context_window=8192,
            max_output_tokens=1024,
        )

    ok, other = tier("https://models.corp.example/v1"), tier("https://api.other.example/v1")
    daemon.config.presets["corp"] = Preset(label="Corp", brain=ok, worker=other, validator=ok)
    await daemon._check_tls()
    assert asked == ["models.corp.example"], asked


def test_a_broken_file_still_shows_its_network_pins_as_managed() -> None:
    from tstd.managed_guard import locked_refusal, managed_paths

    config = _config_with('bogus: 1\nlock:\n  network.proxy: "http://corp.example:8080"\n')
    assert config.managed.broken
    assert locked_refusal(config, ["network.proxy"]) is not None
    assert ["network", "proxy"] in managed_paths(config)


# ── Review of TD-5419, round 9 ─────────────────────────────────────────


def test_the_pinned_default_model_cannot_be_deleted() -> None:
    from tstd import protocol as p
    from tstd.managed_messages import message_refusal

    config = _config_with("lock:\n  active_preset: one\n")
    one = p.DeletePreset.model_construct(type="delete_preset", name="one")
    two = p.DeletePreset.model_construct(type="delete_preset", name="two")
    assert message_refusal(config, one) is not None
    assert message_refusal(config, two) is None


def test_a_pinned_default_the_computer_lacks_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import yaml

    from tstd.config import config_from_data, default_config_yaml

    _policy_is(monkeypatch, "lock:\n  active_preset: nosuch\n")
    config = config_from_data(yaml.safe_load(default_config_yaml()), Path("config.yaml"))
    assert config.managed.broken and "nosuch" in config.managed.reason


def test_a_reload_keeps_the_pinned_default_over_the_live_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = Daemon(data_dir=tmp_path / "d")
    names = sorted(daemon.config.presets)
    assert len(names) >= 2, "the test catalog has several models"
    live, pinned = names[0], names[1]
    daemon.config = daemon.config.model_copy(update={"active_preset": live})
    _policy_is(monkeypatch, f"lock:\n  active_preset: {pinned}\n")
    daemon._reload_user_config()
    assert daemon.config.active_preset == pinned


def test_the_editor_cannot_remove_the_pinned_default() -> None:
    """Round 10: reset_config_value ["presets", <pinned>] removed it."""
    from tstd.managed_guard import default_removal_refusal, locked_refusal

    config = _config_with("lock:\n  active_preset: one\n")
    assert default_removal_refusal(config, "presets.one") is not None
    assert default_removal_refusal(config, "presets") is not None
    assert default_removal_refusal(config, "presets.two") is None
    assert default_removal_refusal(config, "presets.one.brain_every_message") is None
    # Refreshing the default's cards is not a removal (round 11).
    assert locked_refusal(config, ["presets.one"]) is None
    from tstd import protocol as p
    from tstd.managed_messages import message_refusal

    rename = p.SetPresetLabel.model_construct(type="set_preset_label", name="one", label="One")
    assert message_refusal(config, rename) is None, "renaming the default is fine"
