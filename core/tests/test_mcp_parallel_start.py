"""PERF2-12: MCP servers start in the background, together, each under a cap."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
import uuid

import pytest

from tstd.config import McpConfig, McpServerConfig
from tstd.mcp.jsonrpc import McpRemoteTool
from tstd.mcp.loader import McpServerStatus, McpSupervisor, _LiveServer
from tstd.tools.dispatch import ToolDispatcher
from tstd.tools.registry import ToolRegistry


def _running(marker: str) -> list[str]:
    found = subprocess.run(["pgrep", "-f", marker], capture_output=True, check=False)
    return found.stdout.decode().split()


def _supervisor(count: int, **spec: object) -> McpSupervisor:
    servers = {
        f"s{n:02d}": McpServerConfig(transport="stdio", command=["/bin/true"], **spec)  # type: ignore[arg-type]
        for n in range(count)
    }
    return McpSupervisor(McpConfig(servers=servers))


class _Client:
    excluded: tuple[object, ...] = ()

    async def aclose(self) -> None:
        return None


def _up(server_id: str) -> tuple[McpServerStatus, _LiveServer]:
    tool = McpRemoteTool(
        name="ping", description="ping", parameters={"type": "object", "properties": {}}
    )
    live = _LiveServer(server_id=server_id, client=_Client(), remote_tools=[tool])  # type: ignore[arg-type]
    return McpServerStatus(server_id=server_id, status="ok", detail="ready"), live


@pytest.mark.asyncio
async def test_fifty_slow_servers_start_in_about_one_servers_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supervisor = _supervisor(50)
    running = 0
    peak = 0

    async def slow(
        server_id: str, spec: McpServerConfig
    ) -> tuple[McpServerStatus, _LiveServer | None]:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.2)
        running -= 1
        return McpServerStatus(server_id=server_id, status="ok", detail="ready"), None

    monkeypatch.setattr(supervisor, "_connect_one", slow)
    started = time.monotonic()
    statuses = await supervisor.ensure_loaded()
    # One after another this was 50 x 0.2 s = 10 s.
    assert time.monotonic() - started < 2.0
    assert peak == 50
    assert [s.server_id for s in statuses] == sorted(f"s{n:02d}" for n in range(50))


@pytest.mark.asyncio
async def test_a_new_chat_does_not_wait_and_gets_late_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supervisor = _supervisor(2)
    gate = asyncio.Event()

    async def connect(
        server_id: str, spec: McpServerConfig
    ) -> tuple[McpServerStatus, _LiveServer | None]:
        if server_id == "s01":
            await gate.wait()
        return _up(server_id)

    monkeypatch.setattr(supervisor, "_connect_one", connect)
    supervisor.start()
    await asyncio.sleep(0.05)
    registry = ToolRegistry()
    dispatcher = ToolDispatcher(registry)
    started = time.monotonic()
    supervisor.start()
    supervisor.attach(registry, dispatcher)
    assert time.monotonic() - started < 0.1
    names = {tool.name for tool in registry.list_tools()}
    assert any("s00" in n for n in names) and not any("s01" in n for n in names)
    gate.set()
    await supervisor.ensure_loaded()
    assert any("s01" in tool.name for tool in registry.list_tools())
    await supervisor.aclose()


@pytest.mark.asyncio
async def test_a_server_past_its_cap_is_a_failed_row(monkeypatch: pytest.MonkeyPatch) -> None:
    supervisor = _supervisor(2, startup_timeout_seconds=0.05)
    monkeypatch.setattr("tstd.mcp.loader._CAP_MARGIN_SECONDS", 0.1)

    async def connect(
        server_id: str, spec: McpServerConfig
    ) -> tuple[McpServerStatus, _LiveServer | None]:
        if server_id == "s00":
            await asyncio.sleep(60)  # a keychain read that never returns
        return McpServerStatus(server_id=server_id, status="ok", detail="ready"), None

    monkeypatch.setattr(supervisor, "_connect_one", connect)
    started = time.monotonic()
    statuses = await supervisor.ensure_loaded()
    assert time.monotonic() - started < 2.0
    assert [(s.server_id, s.status) for s in statuses] == [("s00", "fail"), ("s01", "ok")]
    assert "did not start within" in statuses[0].detail


@pytest.mark.asyncio
async def test_closing_during_the_start_leaves_no_server_running() -> None:
    marker = f"tstd-mcp-hang-{uuid.uuid4().hex}"
    command = [sys.executable, "-c", f"import time; time.sleep(600)  # {marker}"]
    servers = {f"h{n}": McpServerConfig(transport="stdio", command=command) for n in range(3)}
    supervisor = McpSupervisor(McpConfig(servers=servers))
    supervisor.start()
    for _ in range(50):
        if await asyncio.to_thread(_running, marker):
            break
        await asyncio.sleep(0.05)
    assert await asyncio.to_thread(_running, marker), "never spawned"
    await supervisor.aclose()
    await asyncio.sleep(0.3)
    left = await asyncio.to_thread(_running, marker)
    assert left == [], f"servers still running: {left}"


@pytest.mark.asyncio
async def test_a_server_that_raises_is_a_failed_row_and_the_rest_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supervisor = _supervisor(3)

    async def connect(
        server_id: str, spec: McpServerConfig
    ) -> tuple[McpServerStatus, _LiveServer | None]:
        if server_id == "s01":
            raise RuntimeError("bad server")
        return McpServerStatus(server_id=server_id, status="ok", detail="ready"), None

    monkeypatch.setattr(supervisor, "_connect_one", connect)
    statuses = await supervisor.ensure_loaded()
    assert [(s.server_id, s.status) for s in statuses] == [
        ("s00", "ok"),
        ("s01", "fail"),
        ("s02", "ok"),
    ]


@pytest.mark.asyncio
async def test_a_cancelled_doctor_wait_propagates_and_the_start_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supervisor = _supervisor(1)
    gate = asyncio.Event()

    async def connect(
        server_id: str, spec: McpServerConfig
    ) -> tuple[McpServerStatus, _LiveServer | None]:
        await gate.wait()
        return McpServerStatus(server_id=server_id, status="ok", detail="ready"), None

    monkeypatch.setattr(supervisor, "_connect_one", connect)
    waiter = asyncio.create_task(supervisor.ensure_loaded())
    await asyncio.sleep(0.05)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    gate.set()
    statuses = await supervisor.ensure_loaded()
    assert [s.status for s in statuses] == ["ok"]


@pytest.mark.asyncio
async def test_two_reloads_each_get_their_own_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    supervisor = _supervisor(1)

    async def connect(
        server_id: str, spec: McpServerConfig
    ) -> tuple[McpServerStatus, _LiveServer | None]:
        await asyncio.sleep(0.05)
        return McpServerStatus(server_id=server_id, status="ok", detail="ready"), None

    monkeypatch.setattr(supervisor, "_connect_one", connect)
    first = McpConfig(servers={"a": McpServerConfig(transport="stdio", command=["/bin/true"])})
    second = McpConfig(servers={"b": McpServerConfig(transport="stdio", command=["/bin/true"])})
    rows_a, rows_b = await asyncio.gather(supervisor.reload(first), supervisor.reload(second))
    assert [r.server_id for r in rows_a] == ["a"]
    assert [r.server_id for r in rows_b] == ["b"]


@pytest.mark.asyncio
async def test_after_close_an_attach_starts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    supervisor = _supervisor(1)
    started: list[str] = []

    async def connect(
        server_id: str, spec: McpServerConfig
    ) -> tuple[McpServerStatus, _LiveServer | None]:
        started.append(server_id)
        return McpServerStatus(server_id=server_id, status="ok", detail="ready"), None

    monkeypatch.setattr(supervisor, "_connect_one", connect)
    await supervisor.aclose()
    supervisor.start()
    await asyncio.sleep(0.05)
    assert started == []


@pytest.mark.asyncio
async def test_the_first_call_waits_a_moment_for_a_fast_server_but_not_a_hung_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review of TD-5372 / the M10 harness: a turn sent right after open must
    # still see a server that comes up in a moment.
    supervisor = _supervisor(2)
    hung = asyncio.Event()

    async def connect(
        server_id: str, spec: McpServerConfig
    ) -> tuple[McpServerStatus, _LiveServer | None]:
        if server_id == "s01":
            await hung.wait()
        else:
            await asyncio.sleep(0.05)
        return _up(server_id)

    monkeypatch.setattr(supervisor, "_connect_one", connect)
    registry = ToolRegistry()
    supervisor.start()
    dispatcher = ToolDispatcher(registry)
    supervisor.attach(registry, dispatcher)
    started = time.monotonic()
    await supervisor.settle(0.5)
    waited = time.monotonic() - started
    assert any("s00" in name for name in [t.name for t in registry.list_tools()])
    assert not any("s01" in name for name in [t.name for t in registry.list_tools()])
    assert 0.4 < waited < 1.5, "a hung server holds the first call only for the cap"
    hung.set()
    await supervisor.aclose()


@pytest.mark.asyncio
async def test_the_loop_waits_once_and_stop_ends_the_wait() -> None:
    from tests.test_loop import make_config, start_loop, wait_for_turn
    from tstd.mock import MockProvider, Script
    from tstd.router import TierRouter
    from tstd.session import Session

    waits = 0
    hung = asyncio.Event()

    async def settling() -> None:
        nonlocal waits
        waits += 1
        await hung.wait()  # a server that never comes up within the turn

    session = Session("/tmp/ws")
    session.tools_settling = settling
    provider = MockProvider(default=Script(kind="stream", content="ok"))
    runner = await start_loop(session, TierRouter(lead_turns=80), provider, make_config())
    try:
        await session.add_user_message("first")
        await asyncio.sleep(0.3)
        begun = time.monotonic()
        await session.stop_turn()
        first = await asyncio.wait_for(wait_for_turn(session, 1), 5)
        assert time.monotonic() - begun < 2.0
        assert first.error_code == "stopped"
        assert provider.calls == [], "nothing was sent while waiting"
        await session.add_user_message("second")
        second = await asyncio.wait_for(wait_for_turn(session, 2), 5)
        assert second.failed is False
        assert waits == 1, "only a chat's first call waits"
    finally:
        await runner.cancel()
