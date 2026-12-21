"""In-process Linux computer-use driver (TD-1727).

A frozen onefile ``tstd`` cannot spawn a second copy of itself as
``tstd --cu-mcp`` — the child dies and desktop tools report Connection
lost. On Linux the capture/input backends run in this process instead.
macOS keeps the sidecar (TCC identity). Windows keeps stdio MCP.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from typing import Any

from ..cu_agents import CuAgent
from .protocol import DesktopError, unchanged_screenshot

_STOP_ENV = "TST_CU_MCP_STOP"
# Match standard 1568px VLM capture edge so UI text stays crisp and readable.
_SCREENSHOT_MAX_EDGE = 1568


def _map_error(exc: BaseException) -> DesktopError:
    name = type(exc).__name__
    text = str(exc)
    if name in {"WaylandUnsupportedError", "WaylandCaptureError", "WaylandInputError"}:
        return DesktopError(DesktopError.WAYLAND, text)
    if name == "KillSwitchEngaged":
        return DesktopError("cu_killed", text)
    if name == "WindowFocusError" or "expected the foreground window" in text.casefold():
        return DesktopError("focus_mismatch", text)
    if name == "UnsupportedPlatformError":
        return DesktopError("e20", text)
    return DesktopError("cu_error", text or name)


def _watch_for_double_escape() -> None:
    """Escape twice stops computer use from the moment this driver exists (TD-5491).

    The stdio server starts this watcher itself; in this process nothing else
    would until the first action. It never raises, and does nothing off X11.
    """
    try:
        from tst_cu_mcp import takeover
    except ImportError:
        return
    takeover.start_watching()


class InProcessDesktopDriver:
    """Linux X11/Wayland backends, no child process."""

    def __init__(self) -> None:
        _watch_for_double_escape()
        self.killed = False
        self.platform = "linux"
        # CU-10: (region points, image width, image height) of the last screenshot.
        self._frame: tuple[tuple[int, int, int, int], int, int] | None = None
        # The model's last image (display, PNG bytes) and its frame number.
        self._shown: tuple[int | None, bytes] | None = None
        self._shown_frame = 0

    def set_killed(self, killed: bool) -> None:
        self.killed = bool(killed)
        if killed:
            os.environ[_STOP_ENV] = "1"
        else:
            os.environ.pop(_STOP_ENV, None)

    async def agent_color(self, agent: CuAgent) -> str | None:
        try:
            from tst_cu_mcp.overlay import get_overlay

            return str(get_overlay().use_agent(agent.agent_id, agent.label).color)
        except Exception:
            return None

    async def set_overlay_session(self, active: bool, session: str = "") -> None:
        try:
            from tst_cu_mcp.overlay import get_overlay

            overlay = get_overlay()
            if active:
                overlay.begin_session(session)
            else:
                overlay.end_session(session)
        except Exception:
            return

    async def screenshot(
        self, display: int | None = None, *, unchanged_ok: bool = False, fresh: bool = False
    ) -> str:
        from tst_cu_mcp.capture import capture

        try:
            result = await asyncio.to_thread(
                capture, display_index=display, max_long_edge=_SCREENSHOT_MAX_EDGE
            )
        except Exception as exc:
            raise _map_error(exc) from exc
        # CU-10: the model answers in this image's pixels; keep what maps them.
        self._frame = (result.region_points, result.image_px_width, result.image_px_height)
        png = bytes(result.png_bytes)
        body: dict[str, Any] = {
            "png_base64": base64.b64encode(png).decode("ascii"),
            "width": result.image_px_width,
            "height": result.image_px_height,
        }
        if unchanged_ok:
            # Same display, same bytes as the model's last image: nothing new to show.
            if not fresh and self._shown == (display, png):
                return unchanged_screenshot(self._shown_frame)
            self._shown = (display, png)
            self._shown_frame += 1
            body["frame"] = self._shown_frame
        return json.dumps(body)

    def _to_points(self, x: float, y: float) -> tuple[float, float]:
        """A point in the last screenshot's pixels as a global logical point (CU-10)."""
        frame = self._frame
        if frame is None:
            return x, y
        from tst_cu_mcp.coordinates import image_px_to_global_point

        region, width, height = frame
        try:
            gx, gy = image_px_to_global_point(region, width, height, x, y)
        except ValueError as exc:
            raise DesktopError("bad_point", str(exc)) from exc
        return float(gx), float(gy)

    async def move(self, x: float, y: float, expect_window: str | None = None) -> str:
        from tst_cu_mcp.input_control import move_mouse

        try:
            px, py = self._to_points(x, y)
            await asyncio.to_thread(move_mouse, px, py, expect_window)
        except DesktopError:
            raise
        except Exception as exc:
            raise _map_error(exc) from exc
        return json.dumps({"moved_to": {"x": x, "y": y}})

    async def click(
        self,
        x: float,
        y: float,
        button: str = "left",
        count: int = 1,
        expect_window: str | None = None,
    ) -> str:
        from tst_cu_mcp.input_control import click

        try:
            px, py = self._to_points(x, y)
            await asyncio.to_thread(click, px, py, button, count, expect_window)
        except DesktopError:
            raise
        except Exception as exc:
            raise _map_error(exc) from exc
        return json.dumps({"clicked": {"x": x, "y": y}, "button": button, "count": count})

    async def type_text(self, text: str, expect_window: str | None = None) -> str:
        from tst_cu_mcp.input_control import type_text

        try:
            await asyncio.to_thread(type_text, text, expect_window)
        except Exception as exc:
            raise _map_error(exc) from exc
        return json.dumps({"typed_chars": len(text)})

    async def press_keys(self, combo: str, expect_window: str | None = None) -> str:
        from tst_cu_mcp.input_control import press_keys

        try:
            await asyncio.to_thread(press_keys, combo, expect_window)
        except Exception as exc:
            raise _map_error(exc) from exc
        return json.dumps({"pressed": combo})

    async def scroll(
        self,
        dx: int = 0,
        dy: int = 0,
        x: float | None = None,
        y: float | None = None,
        expect_window: str | None = None,
    ) -> str:
        from tst_cu_mcp.input_control import move_mouse, scroll

        try:
            if x is not None and y is not None:
                px, py = self._to_points(x, y)
                await asyncio.to_thread(move_mouse, px, py, expect_window)
            await asyncio.to_thread(scroll, dx, dy, expect_window)
        except DesktopError:
            raise
        except Exception as exc:
            raise _map_error(exc) from exc
        return json.dumps({"scrolled": {"dx": dx, "dy": dy}})

    async def check_permissions(self) -> dict[str, Any]:
        from tst_cu_mcp.permissions import check_permissions

        try:
            return await asyncio.to_thread(check_permissions, request=False)
        except Exception as exc:
            raise _map_error(exc) from exc

    async def foreground_window(self) -> dict[str, Any]:
        from tst_cu_mcp.focus import foreground_window as read_foreground

        try:
            window = await asyncio.to_thread(read_foreground)
        except Exception as exc:
            raise _map_error(exc) from exc
        return {"app": window.process, "title": window.title}

    async def hit_test(self, x: float, y: float) -> dict[str, Any]:
        from tst_cu_mcp.hit_test import guarded_hit

        try:
            result = await asyncio.to_thread(guarded_hit, x, y)
        except Exception as exc:
            raise _map_error(exc) from exc
        return result if isinstance(result, dict) else {}

    async def aclose(self) -> None:
        return
