"""Newline-delimited JSON-RPC client for an MCP stdio sidecar (TD-3301).

No socket. The child is spawned with stdin/stdout pipes. Stderr is drained
so a chatty sidecar cannot fill the pipe and stall.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

from ..in_time import in_time
from ..logging import get_logger
from .permissions import (
    is_permission_failure,
    is_secure_desktop_failure,
    is_uipi_failure,
)
from .protocol import DesktopError

log = get_logger("tstd.desktop.mcp")

# MCP handshake the sidecar accepts; a date string, not a host.
_PROTOCOL_VERSION = "2024-11-05"
# Screenshots can exceed asyncio's default 64 KiB stream limit.
_STREAM_LIMIT = 16 * 1024 * 1024
_CALL_TIMEOUT = 30.0

#: PyInstaller onefile: a frozen parent that execs itself must tell the
#: child to unpack into a fresh _MEIPASS. Without this the child dies on
#: stdin and desktop tools report "Connection lost" (TD-1726).
_RESET_ENV = "PYINSTALLER_RESET_ENVIRONMENT"


def spawn_env(extra: dict[str, str] | None) -> dict[str, str] | None:
    """Environment for the MCP child.

    Checkout/CI: ``extra`` as given (``None`` inherits the parent).
    Frozen: always a copy of the parent env plus ``PYINSTALLER_RESET_ENVIRONMENT=1``
    so a second ``tstd --cu-mcp`` does not collide with the daemon's extract dir.
    macOS/Windows/Linux all use this spawn; OS protocol differences live in
    ``tst-cu-mcp`` backends, not here.
    """
    if not getattr(sys, "frozen", False):
        return extra
    env = {**os.environ, **(extra or {})}
    env[_RESET_ENV] = "1"
    return env


class StdioMcpClient:
    """One JSON-RPC session over a child process's stdio."""

    def __init__(self, command: list[str], *, env: dict[str, str] | None = None) -> None:
        if not command:
            raise ValueError("MCP sidecar command must be a non-empty argv")
        self._command = command
        # Extra environment merged over the inherited one; None inherits all.
        merged = {**os.environ, **env} if env else None
        self._env = spawn_env(merged)
        self._proc: asyncio.subprocess.Process | None = None
        self._next_id = 1
        self._lock = asyncio.Lock()
        # One start at a time: two calls at once must not spawn two children,
        # and no call goes out before the handshake has.
        self._start_lock = asyncio.Lock()
        self._ready = False
        self._stderr_task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        """True while the child is started and has not exited."""
        return self._proc is not None and self._proc.returncode is None

    async def start(self) -> None:
        if self._ready and self._proc is not None:
            return
        async with self._start_lock:
            if self._ready and self._proc is not None:
                return
            self._proc = await asyncio.create_subprocess_exec(
                *self._command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=_STREAM_LIMIT,
                env=self._env,
            )
            assert self._proc.stderr is not None
            self._stderr_task = asyncio.create_task(self._drain_stderr())
            try:
                await self._send(
                    "initialize",
                    {
                        "protocolVersion": _PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "tstd", "version": "0.5.21"},
                    },
                )
                await self._send("notifications/initialized", None, with_id=False)
            except BaseException:
                # A child that never finished its handshake is not reused.
                await self.aclose()
                raise
            self._ready = True

    async def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        await self.start()
        return await self._send(method, params)

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        await self.start()
        await self._send(method, params, with_id=False)

    async def _send(
        self, method: str, params: dict[str, Any] | None, *, with_id: bool = True
    ) -> Any:
        async with self._lock:
            if not with_id:
                return await self._exchange(method, params, with_id=False)
            return await in_time(
                self._exchange(method, params, with_id=True),
                timeout=_CALL_TIMEOUT,
            )

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        return await self.request(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
        )

    async def aclose(self) -> None:
        proc = self._proc
        self._proc = None
        self._ready = False
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            self._stderr_task = None
        if proc is None:
            return
        if proc.returncode is None:
            proc.terminate()
            try:
                await in_time(proc.wait(), timeout=5.0)
            except TimeoutError:
                proc.kill()
                await proc.wait()

    async def _exchange(
        self,
        method: str,
        params: dict[str, Any] | None,
        *,
        with_id: bool,
    ) -> Any:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdout is None:
            raise DesktopError("cu_error", "computer-use sidecar is not running")
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        req_id: int | None = None
        if with_id:
            req_id = self._next_id
            self._next_id += 1
            message["id"] = req_id
        if params is not None:
            message["params"] = params
        payload = json.dumps(message) + "\n"
        proc.stdin.write(payload.encode("utf-8"))
        await proc.stdin.drain()
        if not with_id:
            return None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                raise DesktopError("cu_error", "computer-use sidecar closed stdout")
            try:
                parsed: Any = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, dict) or parsed.get("id") != req_id:
                continue
            if "error" in parsed:
                err = parsed["error"]
                text = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                code = err.get("code") if isinstance(err, dict) else None
                data = err.get("data") if isinstance(err, dict) else None
                raise McpRpcError(
                    map_mcp_error(str(text)), code if isinstance(code, int) else None, data
                )
            return parsed.get("result")

    async def _drain_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    return
                log.warning("cu-mcp stderr: %s", line.decode("utf-8", errors="replace").rstrip())
        except asyncio.CancelledError:
            return


class McpRpcError(DesktopError):
    """A JSON-RPC error reply: the mapped refusal, plus the server's code and data.

    Callers that only know ``DesktopError`` see the same code and message
    as before; a driver for a server with its own codes (DeskDive's
    -32001 blocked, -32002 busy) reads ``rpc_code`` and ``data``.
    """

    def __init__(self, mapped: DesktopError, rpc_code: int | None, data: Any) -> None:
        super().__init__(mapped.code, mapped.message)
        self.rpc_code = rpc_code
        self.data = data


#: How a sidecar says computer use is stopped. The last two are the person
#: pausing it, or pressing Escape twice, on the sidecar's own overlay.
_STOP_MARKERS = (
    "kill-switch",
    "actuation halted",
    "actuation is disabled",
    "paused by the person:",
    "stopped by the person (escape twice)",
)


def map_mcp_error(message: str) -> DesktopError:
    """Translate a sidecar error string into a typed ``DesktopError``."""
    lower = message.casefold()
    if "expected the foreground window" in lower:
        return DesktopError("focus_mismatch", message)
    if any(marker in lower for marker in _STOP_MARKERS):
        return DesktopError("cu_killed", message)
    if "e20" in lower or "no computer-use backend" in lower:
        return DesktopError("e20", message)
    if "td-2002" in lower or "xwayland display is not a substitute" in lower:
        return DesktopError(DesktopError.WAYLAND, message)
    if is_uipi_failure(message):
        return DesktopError(DesktopError.UIPI, message)
    if is_secure_desktop_failure(message):
        return DesktopError(DesktopError.SECURE_DESKTOP, message)
    if is_permission_failure(message):
        return DesktopError(DesktopError.PERMISSION_DENIED, message)
    return DesktopError("cu_error", message)
