"""End-to-end proof that this is a working MCP server on this platform.

Everything else tests functions. This launches the real entry point as a
subprocess, speaks JSON-RPC to it over stdio, and checks the answers — which is
the only thing that proves the port did not break the surface a client actually
touches.

All requests are written up front and stdin is then closed, so there is no
readline deadlock to tune: the server processes the batch in order and exits at
EOF.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

import pytest
from mcp_types.version import LATEST_HANDSHAKE_VERSION

from tst_cu_mcp.server import INTERNAL_ENV

TOOL_NAMES = {
    "health",
    "check_permissions",
    "get_screen_info",
    "screenshot",
    "move_mouse",
    "click",
    "type_text",
    "press_keys",
    "scroll",
    "get_foreground_window",
    "get_cursor_position",
    "wait",
    "wait_for_window",
    "list_apps",
    "ui_snapshot",
    "ui_action",
    "launch_app",
    "hide_other_apps",
    "unhide_apps",
    "hit_test",
}

TIMEOUT_SECONDS = 60


def rpc(request_id: int | None, method: str, params: dict[str, Any] | None = None) -> str:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        message["id"] = request_id
    if params is not None:
        message["params"] = params
    return json.dumps(message)


def child_env(*, internal: bool = False) -> dict[str, str]:
    """The child's environment, with the internal flag set explicitly.

    Inheriting it would mean a developer who happens to export
    ``TST_CU_MCP_INTERNAL`` sees a different tool list than CI does.
    """
    env = dict(os.environ)
    env.pop(INTERNAL_ENV, None)
    # The server starts its overlay helper at launch (TD-5230); a test child
    # must never put windows on the developer's screen.
    env["TST_CU_MCP_OVERLAY"] = "0"
    # It also watches the keyboard for double Escape from launch on X11; a
    # test child must never read the developer's keys.
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE"):
        env.pop(name, None)
    if internal:
        env[INTERNAL_ENV] = "1"
    return env


def handshake_requests() -> list[str]:
    """Initialize, confirm, list tools — the shortest session that has a surface."""
    return [
        rpc(
            1,
            "initialize",
            {
                "protocolVersion": LATEST_HANDSHAKE_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "tst-cu-mcp-tests", "version": "0"},
            },
        ),
        rpc(None, "notifications/initialized"),
        rpc(2, "tools/list"),
    ]


def run_session(requests: list[str], *, internal: bool = False) -> dict[str, Any]:
    """Write every request up front, close stdin, and return the parsed session."""
    env = child_env(internal=internal)
    completed = subprocess.run(
        [sys.executable, "-m", "tst_cu_mcp"],
        input="\n".join(requests) + "\n",
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
        check=False,
        env=env,
    )
    responses: dict[Any, dict[str, Any]] = {}
    for line in completed.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        if isinstance(message, dict) and "id" in message:
            responses[message["id"]] = message
    return {
        "responses": responses,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "returncode": completed.returncode,
    }


@pytest.fixture(scope="module")
def session() -> dict[str, Any]:
    """Run one stdio session and return its parsed responses keyed by request id."""
    requests = "\n".join(handshake_requests())

    completed = subprocess.run(
        [sys.executable, "-m", "tst_cu_mcp"],
        input=requests + "\n",
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
        check=False,
        env=child_env(),
    )

    responses: dict[int, Any] = {}
    for line in completed.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:  # pragma: no cover - diagnostic path
            pytest.fail(
                "stdout carried a non-JSON line, which corrupts the protocol "
                f"channel: {line!r} ({exc})"
            )
        if isinstance(message, dict) and "id" in message:
            responses[message["id"]] = message

    return {
        "responses": responses,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "returncode": completed.returncode,
    }


class TestHandshake:
    def test_server_responds_to_initialize(self, session: dict[str, Any]) -> None:
        assert 1 in session["responses"], session["stderr"][-2000:]

    def test_initialize_is_not_an_error(self, session: dict[str, Any]) -> None:
        assert "error" not in session["responses"][1], session["responses"][1]

    def test_server_identifies_itself(self, session: dict[str, Any]) -> None:
        result = session["responses"][1]["result"]
        assert result["serverInfo"]["name"] == "tst-cu-mcp"

    def test_server_reports_its_version(self, session: dict[str, Any]) -> None:
        from tst_cu_mcp import __version__

        assert session["responses"][1]["result"]["serverInfo"]["version"] == __version__

    def test_protocol_version_is_negotiated(self, session: dict[str, Any]) -> None:
        assert session["responses"][1]["result"]["protocolVersion"]

    def test_instructions_describe_this_platform(self, session: dict[str, Any]) -> None:
        # The regression this closes: a Windows host used to be handed macOS
        # instructions, telling the model to expect cmd-shortcuts and TCC prompts.
        instructions = session["responses"][1]["result"].get("instructions", "")
        if sys.platform == "win32":
            assert "Windows" in instructions
            assert "macOS" not in instructions
        elif sys.platform == "darwin":
            assert "macOS" in instructions


class TestToolListing:
    def test_every_tool_is_advertised(self, session: dict[str, Any]) -> None:
        listed = {tool["name"] for tool in session["responses"][2]["result"]["tools"]}
        assert listed >= TOOL_NAMES

    def test_no_unexpected_tools(self, session: dict[str, Any]) -> None:
        listed = {tool["name"] for tool in session["responses"][2]["result"]["tools"]}
        assert listed == TOOL_NAMES

    def test_the_episode_bracket_is_not_on_the_model_facing_surface(
        self, session: dict[str, Any]
    ) -> None:
        """``overlay_session`` opens and closes the real-display ring. A model
        that can see it will call it, and a ring left lit by a model says a
        computer-use episode is running when none is."""
        listed = {tool["name"] for tool in session["responses"][2]["result"]["tools"]}
        assert "overlay_session" not in listed
        assert "overlay_agent" not in listed

    def test_the_daemons_own_child_still_gets_the_episode_bracket(self) -> None:
        """The other half: gating it off the model must not take it away from
        the driver that actually paints the ring."""
        result = run_session(handshake_requests(), internal=True)
        listed = {tool["name"] for tool in result["responses"][2]["result"]["tools"]}
        assert "overlay_session" in listed
        assert listed == TOOL_NAMES | {"overlay_session", "overlay_agent"}

    def test_every_tool_has_a_description(self, session: dict[str, Any]) -> None:
        for tool in session["responses"][2]["result"]["tools"]:
            assert tool.get("description"), tool["name"]

    def test_press_keys_advertises_this_platforms_modifiers(self, session: dict[str, Any]) -> None:
        tools = {t["name"]: t for t in session["responses"][2]["result"]["tools"]}
        description = tools["press_keys"]["description"]
        if sys.platform == "win32":
            assert "ctrl" in description
            assert "aliases for ctrl" in description
        elif sys.platform == "darwin":
            assert "cmd" in description


class TestProtocolHygiene:
    def test_stdout_is_protocol_only(self, session: dict[str, Any]) -> None:
        # Any stray print would corrupt the channel. The fixture already fails on
        # unparseable lines; this asserts every line was a JSON-RPC envelope.
        for line in session["stdout"].splitlines():
            if line.strip():
                assert json.loads(line).get("jsonrpc") == "2.0"

    def test_server_exits_cleanly_at_eof(self, session: dict[str, Any]) -> None:
        assert session["returncode"] == 0, session["stderr"][-2000:]

    def test_no_traceback_on_stderr(self, session: dict[str, Any]) -> None:
        assert "Traceback" not in session["stderr"], session["stderr"][-2000:]


class TestBatchedStdin:
    """The transport answers everything written before EOF (TD-4822).

    The module fixture above already writes all three requests in one gulp;
    these tests pin that contract explicitly rather than leaving it
    incidental to whatever else an assertion happens to cover.
    """

    @staticmethod
    def initialize() -> str:
        return rpc(
            1,
            "initialize",
            {
                "protocolVersion": LATEST_HANDSHAKE_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "tst-cu-mcp-tests", "version": "0"},
            },
        )

    def test_every_batched_request_gets_an_answer(self) -> None:
        session = run_session(
            [
                self.initialize(),
                rpc(None, "notifications/initialized"),
                rpc(2, "tools/list"),
            ]
        )
        assert set(session["responses"]) >= {1, 2}, session["stderr"][-2000:]

    def test_batched_session_exits_cleanly_at_eof(self) -> None:
        session = run_session(
            [
                self.initialize(),
                rpc(None, "notifications/initialized"),
                rpc(2, "tools/list"),
            ]
        )
        assert session["returncode"] == 0, session["stderr"][-2000:]
        assert "Traceback" not in session["stderr"], session["stderr"][-2000:]

    def test_peer_cancelled_request_does_not_hang_shutdown(self) -> None:
        # A peer-cancelled request never gets a wire answer, so the drain
        # gate has to hear about settlement from the dispatcher's
        # unanswered-settlement hook instead; otherwise EOF shutdown would
        # wait on it forever.
        session = run_session(
            [
                self.initialize(),
                rpc(None, "notifications/initialized"),
                rpc(2, "tools/list"),
                rpc(None, "notifications/cancelled", {"requestId": 2}),
            ]
        )
        # Whether id 2 was answered depends on whether the cancel landed
        # before or after its handler spawned; either way the process owes us
        # a clean exit and nothing but JSON-RPC envelopes on stdout.
        assert session["returncode"] == 0, session["stderr"][-2000:]
        assert "Traceback" not in session["stderr"], session["stderr"][-2000:]
        for line in session["stdout"].splitlines():
            if line.strip():
                assert json.loads(line).get("jsonrpc") == "2.0"
