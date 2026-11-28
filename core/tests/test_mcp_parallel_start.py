"""PERF2-12: MCP servers start together; the wait is the slowest one's, not the sum."""

from __future__ import annotations

import asyncio
import time

import pytest

from tstd.config import McpConfig, McpServerConfig
from tstd.mcp.loader import McpServerStatus, McpSupervisor, _LiveServer


def _supervisor(count: int) -> McpSupervisor:
    servers = {
        f"s{n:02d}": McpServerConfig(transport="stdio", command=["/bin/true"]) for n in range(count)
    }
    return McpSupervisor(McpConfig(servers=servers))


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
    elapsed = time.monotonic() - started
    # One after another this was 50 x 0.2 s = 10 s.
    assert elapsed < 2.0, elapsed
    assert peak == 50
    assert [s.server_id for s in statuses] == sorted(f"s{n:02d}" for n in range(50))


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
