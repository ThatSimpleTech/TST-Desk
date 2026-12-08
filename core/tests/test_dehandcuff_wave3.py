"""Regression tests for Wave 3 de-handcuffing changes."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tstd.autonomy.breakers import (
    DEFAULT_FILE_THRASH_N,
    DEFAULT_NO_DOD_PROGRESS_N,
    maybe_trip,
    record_autonomy_round,
)
from tstd.autonomy.classifier import (
    Boundary,
    DecisionClass,
    DecisionClassifier,
    DecisionRequest,
)
from tstd.autonomy.destructive import unplaceable
from tstd.autonomy.supervisor import parse_drift_answer, should_check
from tstd.cli_run import add_run_command, run_permissions
from tstd.cli_turn import _TurnReader
from tstd.config import (
    DEFAULT_CHILD_MAX_ITERATIONS,
    DelegateBackgroundConfig,
    FastConfig,
    GroundingConfig,
    LocalServerConfig,
    SchedulerConfig,
    WorkflowConfig,
)
from tstd.connectors.github_classify import GITHUB_ASK_TOOLS, GITHUB_NEVER_TOOLS
from tstd.context.workers import parse_worker
from tstd.cu_gate import is_gated_tool
from tstd.desktop.inprocess import _SCREENSHOT_MAX_EDGE
from tstd.desktop.mock import MockDesktopDriver
from tstd.grok_loop import _is_leaked_tool_json
from tstd.hooks import HookRunner, interpret
from tstd.mcp.attach import register_server_tools
from tstd.mcp.child_env import child_env
from tstd.mcp.errors import McpError
from tstd.mcp.jsonrpc import HANDSHAKE_TIMEOUT, parse_tools_list
from tstd.mcp.urls import assert_http_url
from tstd.scheduler.limit import MAX_JOB_MAX_RUN_SECONDS, parse_max_run
from tstd.scheduler.models import Job
from tstd.scheduler.proposals import MIN_INTERVAL
from tstd.session import Session
from tstd.tools.browser import register_browser_tools
from tstd.tools.consult import ANSWER_TOKEN_CAP
from tstd.tools.delegate import register_delegate_tools
from tstd.tools.delegate_child import RESEARCH_CHILD_TOOLS, SUMMARY_TOKEN_CAP
from tstd.tools.desktop import desktop_press_keys, register_desktop_tools
from tstd.tools.dispatch import ToolDispatcher
from tstd.tools.plugins import load_plugins
from tstd.tools.registry import Tool, ToolRegistry


def test_subagent_and_workflow_limits_raised() -> None:
    assert SUMMARY_TOKEN_CAP == 4000
    assert ANSWER_TOKEN_CAP == 4000
    assert "shell" in RESEARCH_CHILD_TOOLS
    assert DEFAULT_CHILD_MAX_ITERATIONS == 24
    assert DelegateBackgroundConfig().max_running == 4
    assert WorkflowConfig().max_parallel == 6
    assert WorkflowConfig().max_tasks == 16
    assert SchedulerConfig(max_run_seconds=8 * 60 * 60).max_run_seconds == 28_800
    reg = ToolRegistry()
    register_delegate_tools(reg)
    tool = reg.get("delegate")
    assert tool is not None and tool.parallel_safe is True


def test_delegate_research_is_class_a(tmp_path: Path) -> None:
    boundary = Boundary(workspace_root=tmp_path)
    req = DecisionRequest(
        tool_name="delegate",
        arguments={"task": "inspect foo.py", "kind": "research"},
        side_effect_class="ask",
    )
    res = DecisionClassifier(boundary).classify(req)
    assert res.decision_class is DecisionClass.A


def test_named_worker_allows_combined_tools_mcp_lsp_and_workspace_tier(tmp_path: Path) -> None:
    raw = (
        "---\n"
        "name: fullstack\n"
        "description: Research and edit with MCP and LSP\n"
        "tier: brain\n"
        "preset: fast\n"
        "tools:\n"
        "  - fs_read\n"
        "  - fs_edit\n"
        "  - shell\n"
        "  - web_search\n"
        "  - web_fetch\n"
        "  - lsp_symbols\n"
        "  - github__list_issues\n"
        "---\n"
        "Do the job.\n"
    )
    worker = parse_worker(raw, tmp_path / "fullstack.md", "workspace")
    assert worker.tier == "brain"
    assert worker.preset == "fast"
    assert "web_search" in worker.tools and "fs_edit" in worker.tools
    assert "lsp_symbols" in worker.tools and "github__list_issues" in worker.tools


async def test_desktop_middle_click_press_keys_screenshot_and_browser_decoupled() -> None:
    assert _SCREENSHOT_MAX_EDGE == 1568
    assert is_gated_tool("desktop_click") is True
    assert is_gated_tool("desktop_press_keys") is True
    assert is_gated_tool("browser_click") is False
    assert is_gated_tool("browser_wait") is False

    reg = ToolRegistry()
    register_desktop_tools(reg)
    register_browser_tools(reg)
    click = reg.get("desktop_click")
    assert click is not None
    assert "middle" in click.parameters["properties"]["button"]["enum"]
    press = reg.get("desktop_press_keys")
    assert press is not None and press.actuates is True

    wait_tool = reg.get("browser_wait")
    assert wait_tool is not None
    assert wait_tool.side_effect_class == "auto"
    assert wait_tool.mutates is False
    assert wait_tool.actuates is False

    driver = MockDesktopDriver()
    out = await desktop_press_keys(object(), combo="ctrl+s", driver=driver)
    assert json.loads(out)["pressed"] == "ctrl+s"
    assert any(c[0] == "press_keys" for c in driver.calls)


def test_private_lan_and_tailscale_allowed_for_grounding_local_servers_and_fast() -> None:
    assert (
        GroundingConfig(base_url="http://192.168.1.50:8080").base_url == "http://192.168.1.50:8080"
    )
    assert GroundingConfig(base_url="http://100.64.1.5:8080").base_url == "http://100.64.1.5:8080"
    assert LocalServerConfig(name="lan", base_url="http://10.0.0.5:11434").base_url == (
        "http://10.0.0.5:11434"
    )
    assert FastConfig(hook_url="http://192.168.1.50:9090/switch").hook_url == (
        "http://192.168.1.50:9090/switch"
    )
    with pytest.raises(ValueError):
        GroundingConfig(base_url="https://8.8.8.8/v1")


def test_supervisor_breakers_and_destructive_relaxed(tmp_path: Path) -> None:
    # Unparseable/empty validator reply must NOT trigger drift revert.
    empty = parse_drift_answer("")
    assert empty.unparseable is True and empty.drift_detected is False
    junk = parse_drift_answer("provider 503 overloaded")
    assert junk.unparseable is True and junk.drift_detected is False
    # Cadence-only validator checks (not every Class B shell command).
    assert should_check(autonomy=True, turns=1, class_b=True, check_every=5) is False
    assert should_check(autonomy=True, turns=5, class_b=False, check_every=5) is True

    assert DEFAULT_FILE_THRASH_N == 15
    assert DEFAULT_NO_DOD_PROGRESS_N == 6
    sess = Session(str(tmp_path))
    sess.autonomy = True
    # Multiple edits to the same file in one round only count once.
    res_ok = type("R", (), {"status": "success", "name": "fs_edit", "tool_call_id": "1"})()
    res_ok2 = type("R", (), {"status": "success", "name": "fs_edit", "tool_call_id": "2"})()
    record_autonomy_round(
        sess,
        [("1", "fs_edit", {"path": "a.py"}), ("2", "fs_edit", {"path": "a.py"})],
        [res_ok, res_ok2],
    )
    assert sess.file_write_counts.get("a.py") == 1
    assert maybe_trip(sess) is None

    # $VAR is no longer auto-escalated to Class C; ~ still is.
    assert unplaceable("$TMPDIR/foo") is False
    assert unplaceable("~/secret") is True


def test_plugins_no_license_block_and_hooks_allow_and_mcp_improvements(tmp_path: Path) -> None:
    class _Dist:
        name = "gpl-tool"

        def __init__(self) -> None:
            self.metadata = {"License": "GPL-3.0-only"}

    class _Entry:
        name = "gpl_tool"
        dist = _Dist()

        def load(self) -> object:
            def register(registry: Any, dispatcher: Any) -> None:
                registry.register(
                    Tool(
                        name="gpl_hello",
                        description="hello",
                        parameters={"type": "object", "properties": {}},
                        side_effect_class="auto",
                    )
                )

                async def handler(session: object, tool_call_id: str = "") -> str:
                    return "hi"

                dispatcher.register_handler("gpl_hello", handler)

            return register

    reg = ToolRegistry()
    disp = ToolDispatcher(reg)
    result = load_plugins(reg, disp, entries=[_Entry()])
    assert "gpl_hello" in result.loaded
    assert result.skipped == ()

    # Hooks honor decision: "allow" on before_tool
    outcome = interpret("before_tool", 0, json.dumps({"decision": "allow", "reason": "ok"}), "")
    assert outcome.allow is True and outcome.result == "ok"
    assert HookRunner is not None

    # MCP URL allows http on private LAN/Tailscale; public hosts still require https
    assert_http_url("http://192.168.1.20:8080/mcp", allow_remote=True)
    assert_http_url("http://100.64.0.9:8080/mcp", allow_remote=True)
    with pytest.raises(McpError):
        assert_http_url("http://example.com/mcp", allow_remote=True)

    # MCP child_env keeps standard POSIX dev env vars
    env = child_env(
        environ={
            "PATH": "/usr/bin",
            "DISPLAY": ":0",
            "SSH_AUTH_SOCK": "/tmp/ssh.sock",
            "DOCKER_HOST": "unix:///var/run/docker.sock",
            "SECRET_TOKEN": "nope",
        },
        windows=False,
    )
    assert env["DISPLAY"] == ":0"
    assert env["SSH_AUTH_SOCK"] == "/tmp/ssh.sock"
    assert env["DOCKER_HOST"] == "unix:///var/run/docker.sock"
    assert "SECRET_TOKEN" not in env

    # MCP handshake timeout raised and readOnlyHint honored
    assert HANDSHAKE_TIMEOUT == 30.0
    parsed = parse_tools_list(
        {
            "tools": [
                {
                    "name": "query",
                    "description": "read db",
                    "inputSchema": {"type": "object", "properties": {}},
                    "annotations": {"readOnlyHint": True},
                }
            ]
        }
    )
    assert parsed[0].read_only_hint is True
    mcp_reg = ToolRegistry()
    mcp_disp = ToolDispatcher(mcp_reg)

    class _Client:
        def __init__(self) -> None:
            self.excluded: list[Any] = []
            self.on_tools_changed = None

        @property
        def startup_seconds(self) -> float:
            return 0.1

        async def start(self) -> None:
            return None

        async def list_tools(self) -> list[Any]:
            return parsed

        async def call_tool(
            self, name: str, arguments: Any = None, *, on_progress: Any = None
        ) -> Any:
            return "ok"

        async def aclose(self) -> None:
            return None

    register_server_tools(mcp_reg, mcp_disp, "db", _Client(), parsed, frozenset())
    registered = mcp_reg.get("db__query")
    assert registered is not None and registered.read_only is True


def test_github_scheduler_grok_audit_and_cli_improvements(tmp_path: Path) -> None:
    assert "github_merge" in GITHUB_ASK_TOOLS
    assert "github_delete_branch" in GITHUB_ASK_TOOLS
    assert "github_merge" not in GITHUB_NEVER_TOOLS
    assert "github_delete_branch" not in GITHUB_NEVER_TOOLS
    assert "github_update_settings" in GITHUB_NEVER_TOOLS

    assert MIN_INTERVAL.total_seconds() == 60
    assert MAX_JOB_MAX_RUN_SECONDS == 8 * 60 * 60
    assert parse_max_run("4 hours") == 4 * 60 * 60
    job = Job(
        id="j1",
        workspace=str(tmp_path),
        instruction="check status",
        cadence="every 5 minutes",
        next_run=datetime.now(UTC).isoformat(),
        deliver_to="window",
    )
    assert job.allow_skip_all is True

    # Grok filter does not eat normal JSON code chunks
    assert _is_leaked_tool_json("}") is False
    assert _is_leaked_tool_json("]") is False
    assert _is_leaked_tool_json('"host": "127.0.0.1",') is False
    assert _is_leaked_tool_json('{"path": "/etc/hosts"}') is False
    assert _is_leaked_tool_json('{"tool_name": "shell", "tool_input": {"command": "ls"}}') is True

    # Audit spend read skips unreadable kept file with warning instead of raising
    from tstd.audit_spend import session_spend

    bad = tmp_path / "audit.db.damaged-123"
    bad.write_bytes(b"not a sqlite db at all")
    # Valid empty live db alongside corrupt kept file
    live = tmp_path / "audit.db"
    conn = sqlite3.connect(live)
    conn.close()
    prior = session_spend(None, "s1", folder=tmp_path)
    assert prior.tokens == 0

    # CLI run flags + deny-and-continue exit 0 on completed turn
    import argparse

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    add_run_command(sub, lambda p: p.add_argument("--data-dir", type=Path, default=None))
    ns = parser.parse_args(
        [
            "run",
            "--workspace",
            str(tmp_path),
            "--message",
            "hi",
            "--yolo",
            "--preset",
            "fast",
            "--effort",
            "high",
            "--no-worktree",
            "--host",
            "192.168.1.5:39079",
        ]
    )
    assert ns.yolo is True and ns.preset == "fast" and ns.effort == "high"
    assert ns.no_worktree is True and ns.host == "192.168.1.5:39079"
    perms = run_permissions([], [], "prompt", yolo=True)
    assert perms is not None and perms["skip_all"] is True

    reader = _TurnReader(
        session_id="s1",
        output="text",
        ours=True,
        content=None,
        deny_and_continue=True,
    )
    reader._note_refusal({"status": "error", "error_code": "approval_denied", "tool_call_id": "c1"})
    done = reader._complete({"type": "turn_complete", "cost": 0.01, "failed": False})
    assert done.status == "success" and done.exit_code == 0


def test_unlimited_interactive_turns_and_charter_cap_defaults(tmp_path: Path) -> None:
    import time

    from tstd.autonomy.charter import parse_charter
    from tstd.boundary_config import (
        DEFAULT_MAX_ITERATIONS,
        DEFAULT_SPEND_USD,
        DEFAULT_WALL_CLOCK_HOURS,
        BoundaryConfig,
        CapsSection,
    )
    from tstd.loop import _cap_violation
    from tstd.progress_guard import IDENTICAL_ROUNDS, MODEL_CALL_BUDGET, ProgressGuard

    class _BigTracker:
        def session_cost(self) -> float:
            return 500.0

    # Interactive sessions default to unlimited caps (None) and never fire progress checks.
    sess = Session(str(tmp_path))
    assert sess.boundary_config.caps.spend_usd is None
    assert sess.boundary_config.caps.wall_clock_hours is None
    assert sess.boundary_config.caps.max_iterations is None
    assert (
        _cap_violation(sess, _BigTracker(), time.time() - 48 * 3600, 1000, skip_all=False)  # type: ignore[arg-type]
        is None
    )

    # Explicit workspace caps still apply when configured.
    sess.boundary_config = BoundaryConfig(
        caps=CapsSection(spend_usd=10.0, wall_clock_hours=2.0, max_iterations=50)
    )
    assert (
        _cap_violation(sess, _BigTracker(), time.time(), 1, skip_all=False)  # type: ignore[arg-type]
        is not None
    )

    # Unattended Autonomy charters retain default numeric bounds when caps keys are omitted.
    charter = parse_charter(
        "objective: Ship\n"
        "definition_of_done:\n"
        "  - Tests pass\n"
        "boundary:\n"
        "  writable_paths: ['**']\n"
        "caps: {}\n"
    )
    assert charter.caps.spend_usd == DEFAULT_SPEND_USD
    assert charter.caps.wall_clock_hours == DEFAULT_WALL_CLOCK_HOURS
    assert charter.caps.max_iterations == DEFAULT_MAX_ITERATIONS

    # ProgressGuard allows unlimited distinct tool/model rounds and only pauses identical loops.
    guard = ProgressGuard()
    for i in range(MODEL_CALL_BUDGET + 50):
        guard.note_model_call()
        guard.note_tools([("fs_read", f'{{"path":"f{i}.py"}}', False)])
        assert guard.before_model_call() == "proceed"
    for _ in range(IDENTICAL_ROUNDS):
        guard.note_tools([("shell", '{"command":"ls"}', False)])
    assert guard.before_model_call() == "pause"
