"""Live desktop driver: ``mcp/tst-cu-mcp`` over stdio (TD-3301).

macOS, Windows, and Linux X11 are the live platforms (the sidecar's own
backends). Other OS values still refuse with ``e20``. The mock works on
any host.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from ..cu_agents import CuAgent, current_cu_agent
from ..in_time import in_time
from .permissions import parse_mcp_permissions_result
from .protocol import DesktopError, unchanged_screenshot
from .stdio_mcp import StdioMcpClient, map_mcp_error

LIVE_PLATFORMS = frozenset({"darwin", "win32", "linux"})
_T = TypeVar("_T")

# Product tools → existing MCP tool names. CU-10: a point is in the last
# screenshot's image space (what the model was shown), and the server maps it
# with that screenshot's metadata; before any screenshot it is global points.
MCP_TOOLS = {
    "screenshot": "screenshot",
    "move": "move_mouse",
    "click": "click",
    "type": "type_text",
    "press_keys": "press_keys",
    "scroll": "scroll",
}


class McpDesktopDriver:
    """Spawn the computer-use MCP server as a stdio child. No socket."""

    def __init__(
        self,
        command: list[str],
        *,
        platform: str | None = None,
        client: StdioMcpClient | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        import sys

        self._command = command
        self._platform = sys.platform if platform is None else platform
        self.platform = self._platform
        self._client = client if client is not None else StdioMcpClient(command, env=env)
        self.killed = False
        # TD-5227: which session's cursor the sidecar draws next.
        self._agent_lock = asyncio.Lock()
        # CU-10: the last screenshot's pixel size and the screen region it covered.
        self._frame: dict[str, Any] | None = None
        # Skip unchanged frames: the sidecar's last frame_id, the model's last
        # image (frame_id, display), and whether the sidecar takes since_id.
        self._last_frame_id: int | None = None
        self._shown: tuple[int | None, int | None] | None = None
        self._since_ok = True
        self._announced: tuple[str, str] | None = None
        self._colors: dict[str, str] = {}

    def set_killed(self, killed: bool) -> None:
        self.killed = bool(killed)

    async def agent_color(self, agent: CuAgent) -> str | None:
        """Name ``agent`` to the sidecar; its cursor color, or None if unknown."""
        async with self._agent_lock:
            return await self._announce(agent)

    async def _announce(self, agent: CuAgent) -> str | None:
        label = agent.label
        if self._announced == (agent.agent_id, label):
            return self._colors.get(agent.agent_id)
        try:
            result = await self._client.call_tool(
                "overlay_agent", {"agent_id": agent.agent_id, "label": label}
            )
            color = _agent_color(result)
        except Exception:
            return None
        self._announced = (agent.agent_id, label)
        if color is not None:
            self._colors[agent.agent_id] = color
        return color

    async def _as_agent(self, act: Callable[[], Awaitable[_T]]) -> _T:
        """Run one pointer action as the acting session (TD-5227).

        The sidecar draws the cursor of whichever agent it was last told
        about, so naming the agent and acting happen under one lock: two
        sessions acting at once cannot swap each other's cursors.
        """
        agent = current_cu_agent.get()
        async with self._agent_lock:
            if agent is not None:
                await self._announce(agent)
            return await act()

    async def set_overlay_session(self, active: bool, session: str = "") -> None:
        """Tell the sidecar one session's computer-use episode opened or closed."""
        try:
            await self._client.call_tool(
                "overlay_session", {"active": bool(active), "session": session}
            )
        except Exception:
            return

    def _refuse_if_no_live_path(self) -> None:
        if self._platform in LIVE_PLATFORMS or self._platform.startswith("linux"):
            return
        raise DesktopError(
            "e20",
            f"no live desktop computer-use path for {self._platform!r}; "
            "supported live platforms: darwin, win32, linux",
        )

    def _refuse_if_killed(self) -> None:
        if self.killed:
            raise DesktopError("cu_killed", "computer-use kill-switch is engaged")

    async def check_permissions(self) -> dict[str, Any]:
        """Probe the sidecar. ``request=False`` — never wait on a TCC dialog."""
        try:
            result = await in_time(
                self._client.call_tool("check_permissions", {"request": False}),
                timeout=3.0,
            )
        except TimeoutError:
            return {"all_granted": False, "timed_out": True}
        return parse_mcp_permissions_result(result)

    async def screenshot(
        self, display: int | None = None, *, unchanged_ok: bool = False, fresh: bool = False
    ) -> str:
        # Capture is allowed on a live path even when the kill-switch is on.
        self._refuse_if_no_live_path()
        arguments: dict[str, Any] = {}
        if display is not None:
            arguments["display"] = display
        since = self._since_for(display) if unchanged_ok and not fresh else None
        if since is not None:
            arguments["since_id"] = since
        try:
            result = await self._client.call_tool(MCP_TOOLS["screenshot"], arguments)
            _content_blocks(result)
        except DesktopError as exc:
            if since is None or not _rejects_since(exc):
                raise
            # An older sidecar that refuses the argument: never send it again.
            self._since_ok = False
            since = None
            del arguments["since_id"]
            result = await self._client.call_tool(MCP_TOOLS["screenshot"], arguments)
        meta = _meta_of(result)
        if since is not None and meta.get("status") == "unchanged" and not _has_image(result):
            # The model's last image still holds, and so does its coordinate frame.
            return unchanged_screenshot(since)
        self._frame = _frame_of(result)
        frame_id = meta.get("frame_id")
        self._last_frame_id = frame_id if isinstance(frame_id, int) else None
        if unchanged_ok:
            self._shown = (self._last_frame_id, display)
        return _screenshot_json(result, self._last_frame_id if unchanged_ok else None)

    def _since_for(self, display: int | None) -> int | None:
        """The frame to compare against: the model's last image, if still the sidecar's last."""
        if not self._since_ok or self._shown is None:
            return None
        frame_id, shown_display = self._shown
        if frame_id is None or frame_id != self._last_frame_id or display != shown_display:
            return None
        return frame_id

    async def move(self, x: float, y: float, expect_window: str | None = None) -> str:
        self._refuse_if_no_live_path()
        self._refuse_if_killed()
        result = await self._as_agent(
            lambda: self._client.call_tool(
                MCP_TOOLS["move"], _point_args(x, y, expect_window, self._frame)
            )
        )
        return json.dumps({"moved_to": {"x": x, "y": y}, "sidecar": result}, default=str)

    async def click(
        self,
        x: float,
        y: float,
        button: str = "left",
        count: int = 1,
        expect_window: str | None = None,
    ) -> str:
        self._refuse_if_no_live_path()
        self._refuse_if_killed()
        args = _point_args(x, y, expect_window, self._frame)
        args["button"] = button
        args["count"] = count
        result = await self._as_agent(lambda: self._client.call_tool(MCP_TOOLS["click"], args))
        return json.dumps(
            {"clicked": {"x": x, "y": y}, "button": button, "count": count, "sidecar": result},
            default=str,
        )

    async def type_text(self, text: str, expect_window: str | None = None) -> str:
        self._refuse_if_no_live_path()
        self._refuse_if_killed()
        args: dict[str, Any] = {"text": text}
        if expect_window is not None:
            args["expect_window"] = expect_window
        await self._client.call_tool(MCP_TOOLS["type"], args)
        return json.dumps({"typed_chars": len(text)})

    async def press_keys(self, combo: str, expect_window: str | None = None) -> str:
        self._refuse_if_no_live_path()
        self._refuse_if_killed()
        args: dict[str, Any] = {"combo": combo}
        if expect_window is not None:
            args["expect_window"] = expect_window
        await self._client.call_tool(MCP_TOOLS["press_keys"], args)
        return json.dumps({"pressed": combo})

    async def scroll(
        self,
        dx: int = 0,
        dy: int = 0,
        x: float | None = None,
        y: float | None = None,
        expect_window: str | None = None,
    ) -> str:
        self._refuse_if_no_live_path()
        self._refuse_if_killed()
        args: dict[str, Any] = {"dx": dx, "dy": dy, "coordinate_space": "points"}
        if x is not None and y is not None:
            args.update(_point_args(x, y, None, self._frame))
        if expect_window is not None:
            args["expect_window"] = expect_window
        await self._as_agent(lambda: self._client.call_tool(MCP_TOOLS["scroll"], args))
        return json.dumps({"scrolled": {"dx": dx, "dy": dy}})

    async def foreground_window(self) -> dict[str, Any]:
        # Read-only, like screenshot. The fixed message is deliberate:
        # a sidecar error can quote a window title or a path.
        self._refuse_if_no_live_path()
        try:
            result = await self._client.call_tool("get_foreground_window", {})
        except Exception as exc:
            raise DesktopError("cu_error", "foreground window was not read") from exc
        return _hit_json(result)

    async def hit_test(self, x: float, y: float) -> dict[str, Any]:
        # Observe only: kill-switch must not block this, same as screenshot.
        self._refuse_if_no_live_path()
        result = await self._client.call_tool(
            "hit_test",
            {"x": x, "y": y, "coordinate_space": "image"},
        )
        return _hit_json(result)

    async def aclose(self) -> None:
        await self._client.aclose()


def _agent_color(result: Any) -> str | None:
    """The ``color`` from an ``overlay_agent`` reply (a JSON text block)."""
    for block in _content_blocks(result):
        text = block.get("text") if isinstance(block, dict) else getattr(block, "text", None)
        if not isinstance(text, str):
            continue
        try:
            body = json.loads(text)
        except json.JSONDecodeError:
            continue
        color = body.get("color") if isinstance(body, dict) else None
        if isinstance(color, str) and len(color) == 7 and color.startswith("#"):
            return color
    return None


def _point_args(
    x: float, y: float, expect_window: str | None, frame: dict[str, Any] | None = None
) -> dict[str, Any]:
    """A point the model gave, in the space of the image it was shown (CU-10)."""
    args: dict[str, Any] = {"x": x, "y": y, "coordinate_space": "points"}
    if frame is not None:
        args.update(
            coordinate_space="image",
            image_width=frame["width"],
            image_height=frame["height"],
            region=frame["region"],
        )
    if expect_window is not None:
        args["expect_window"] = expect_window
    return args


def _frame_of(result: Any) -> dict[str, Any] | None:
    """The screenshot's image size and captured region, from its metadata block."""
    for block in _content_blocks(result):
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        try:
            meta = json.loads(str(block.get("text", "")))
        except json.JSONDecodeError:
            continue
        if not isinstance(meta, dict):
            continue
        size, region = meta.get("image_px"), meta.get("captured_region_points")
        if isinstance(size, dict) and isinstance(region, dict):
            try:
                return {
                    "width": int(size["width"]),
                    "height": int(size["height"]),
                    "region": {k: int(region[k]) for k in ("x", "y", "width", "height")},
                }
            except (KeyError, TypeError, ValueError):
                return None
    return None


def _screenshot_json(result: Any, frame: int | None = None) -> str:
    """Pull a PNG out of an MCP ``tools/call`` result."""
    content = _content_blocks(result)
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "image" and isinstance(block.get("data"), str):
            body: dict[str, Any] = {"png_base64": block["data"]}
            if frame is not None:
                body["frame"] = frame
            return json.dumps(body)
    raise map_mcp_error(f"screenshot returned no image: {result!r}")


def _meta_of(result: Any) -> dict[str, Any]:
    """The first JSON object among the result's text blocks, or empty."""
    for block in _content_blocks(result):
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        try:
            meta = json.loads(str(block.get("text", "")))
        except json.JSONDecodeError:
            continue
        if isinstance(meta, dict):
            return meta
    return {}


def _has_image(result: Any) -> bool:
    return any(
        isinstance(block, dict) and block.get("type") == "image"
        for block in _content_blocks(result)
    )


def _rejects_since(exc: DesktopError) -> bool:
    """A sidecar from before ``since_id`` refusing it as an unknown argument."""
    return "since_id" in exc.message or getattr(exc, "rpc_code", None) == -32602


def _hit_json(result: Any) -> dict[str, Any]:
    """Pull a Design-mode node out of an MCP ``tools/call`` result."""
    for block in _content_blocks(result):
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        text = block.get("text")
        if not isinstance(text, str):
            continue
        try:
            parsed: Any = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return {}


def _content_blocks(result: Any) -> list[Any]:
    if isinstance(result, dict):
        if result.get("isError"):
            text = ""
            for block in result.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "text":
                    text = str(block.get("text", ""))
                    break
            raise map_mcp_error(text or "computer-use sidecar returned an error")
        raw = result.get("content")
        if isinstance(raw, list):
            return raw
    if isinstance(result, list):
        return result
    return []
