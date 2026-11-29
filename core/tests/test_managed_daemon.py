"""A machine policy as the window meets it (TD-5419): shown, refused, enforced at use."""

from __future__ import annotations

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
    assert managed["automatic_updates"] is False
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
