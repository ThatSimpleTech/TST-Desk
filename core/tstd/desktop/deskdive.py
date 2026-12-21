"""DeskDive as the desktop backend (``computer_use.backend: deskdive``).

DeskDive is an outside open-source computer-use MCP server (MIT OR
Apache-2.0). ``deskdive mcp`` speaks line-delimited JSON-RPC on stdio, so
it runs over the same client as tst-cu-mcp; this driver maps the product
tools onto its ``desktop_observe`` and ``desktop_act``.

No envelope is sent: DeskDive fills one from this connection's last
observation and its current counters, so an action lands on the frame
the daemon saw last. One sent from here would go stale after every action.
Point actions are ``client_managed``: DeskDive does not capture and judge
after each one, and the model looks for itself, as with tst-cu-mcp.

DeskDive draws its own overlay and has no accessibility hit test, so the
ring, per-session cursors and Design mode's hit test do nothing here.

TST Desk's Stop also stops DeskDive's own session (``session_stop``). Over
MCP that session cannot be resumed (``session_resume`` only reads), but a
new ``deskdive mcp`` without a resident DeskDive starts a fresh one, so the
first call after Resume starts a new child.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..cu_agents import CuAgent
from ..logging import get_logger
from .deskdive_wire import (
    act_outcome,
    chord,
    is_paused,
    jpeg_to_png,
    norm_point,
    refusal,
    tool_body,
)
from .permissions import normalize_cu_platform
from .protocol import DesktopError, is_system_surface, unchanged_screenshot, window_matches
from .stdio_mcp import StdioMcpClient

log = get_logger("tstd.desktop.deskdive")

#: The capture's long edge, the same as tst-cu-mcp's, so both show the model one size.
MAX_EDGE = 1568
DEFAULT_ARGV = ("deskdive", "mcp")
KILLED = "computer-use kill-switch is engaged"


@dataclass(frozen=True)
class _Frame:
    """The model's last image: what its pixel points are relative to."""

    width: int
    height: int
    monitor_id: str | None


class DeskDiveDesktopDriver:
    """Spawn ``deskdive mcp`` as a stdio child. No socket."""

    def __init__(
        self,
        command: list[str],
        *,
        platform: str | None = None,
        client: StdioMcpClient | None = None,
        person_away: Callable[[], bool] | None = None,
    ) -> None:
        self._command = command
        self.platform = sys.platform if platform is None else platform
        self._client = client if client is not None else StdioMcpClient(command)
        # True while everyone using TST Desk is on a phone or another computer.
        self._person_away = person_away
        self.killed = False
        self._frame: _Frame | None = None
        self._monitors: list[str] = []
        # The last observation on this connection, the one the model last saw,
        # and whether the screen has stayed the same between the two.
        self._latest: int | None = None
        self._shown: int | None = None
        self._shown_current = False
        self._window: dict[str, Any] | None = None
        self._pointer: dict[str, float] | None = None
        # Our Stop sent session_stop to the running child; after Resume the
        # next call replaces that child, whose session stays stopped.
        self._stop_task: asyncio.Task[None] | None = None
        self._stopped_child = False
        self._restart = False
        self._restart_lock = asyncio.Lock()

    def set_killed(self, killed: bool) -> None:
        killed = bool(killed)
        if killed and not self.killed:
            self._restart = False
            self._stop_child()
        elif self.killed and not killed and self._stopped_child:
            self._restart = True
            self._forget_view()
        self.killed = killed

    def _stop_child(self) -> None:
        """Send ``session_stop`` on the running loop. Never raises: Stop holds without it."""
        if not self._client.running:
            return  # nothing started, so nothing to stop
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            log.warning("DeskDive was not stopped: no event loop to send session_stop on")
            return
        self._stopped_child = True
        self._stop_task = loop.create_task(self._session_stop(), name="deskdive-session-stop")

    async def _session_stop(self) -> None:
        try:
            await self._client.call_tool("session_stop", {})
        except Exception:
            log.warning("DeskDive session_stop failed; TST Desk still refuses", exc_info=True)

    def _forget_view(self) -> None:
        """Drop what the old child showed: points need a screenshot from the new one."""
        self._frame = None
        self._monitors = []
        self._latest = None
        self._shown = None
        self._shown_current = False
        self._window = None
        self._pointer = None

    async def _replace_stopped_child(self) -> None:
        """Close the child our Stop ended; the client starts a new one on its next call."""
        async with self._restart_lock:
            if not self._restart:
                return
            if self._stop_task is not None and not self._stop_task.done():
                self._stop_task.cancel()
            self._stop_task = None
            await self._client.aclose()
            self._restart = self._stopped_child = False

    async def set_overlay_session(self, active: bool, session: str = "") -> None:
        return

    async def agent_color(self, agent: CuAgent) -> str | None:
        return None

    async def screenshot(
        self, display: int | None = None, *, unchanged_ok: bool = False, fresh: bool = False
    ) -> str:
        monitor = await self._monitor_for(display)
        args = self._capture_args(monitor)
        same_view = self._frame is not None and self._frame.monitor_id == monitor
        skip = unchanged_ok and not fresh
        if skip and self._shown_current and same_view and self._latest is not None:
            args["since_observation_id"] = self._latest
        image = await self._observe(args)
        if image is None:
            return unchanged_screenshot(self._shown)
        png, width, height = await asyncio.to_thread(jpeg_to_png, base64.b64decode(image))
        self._frame = _Frame(width, height, monitor)
        body: dict[str, Any] = {
            "png_base64": base64.b64encode(png).decode("ascii"),
            "width": width,
            "height": height,
        }
        self._shown_current = unchanged_ok
        if unchanged_ok:
            self._shown = self._latest
            body["frame"] = self._latest
        return json.dumps(body)

    async def move(self, x: float, y: float, expect_window: str | None = None) -> str:
        point = self._point(x, y)
        await self._guard(expect_window)
        outcome = await self._act({"move": {"target": {"point": point}}}, pointer=point)
        return json.dumps({"moved_to": {"x": x, "y": y}, "deskdive": outcome})

    async def click(
        self,
        x: float,
        y: float,
        button: str = "left",
        count: int = 1,
        expect_window: str | None = None,
    ) -> str:
        point = self._point(x, y)
        await self._guard(expect_window)
        action = {"click": {"target": {"point": point}, "button": button, "count": count}}
        outcome = await self._act(action, pointer=point)
        return json.dumps(
            {"clicked": {"x": x, "y": y}, "button": button, "count": count, "deskdive": outcome}
        )

    async def type_text(self, text: str, expect_window: str | None = None) -> str:
        await self._guard(expect_window)
        outcome = await self._act({"text": text}) if text else {}
        # The text itself is never echoed back.
        return json.dumps({"typed_chars": len(text), "deskdive": outcome})

    async def press_keys(self, combo: str, expect_window: str | None = None) -> str:
        names = chord(combo, self.platform)
        await self._guard(expect_window)
        outcome = await self._act({"key": {"chord": names}})
        return json.dumps({"pressed": combo, "deskdive": outcome})

    async def scroll(
        self,
        dx: int = 0,
        dy: int = 0,
        x: float | None = None,
        y: float | None = None,
        expect_window: str | None = None,
    ) -> str:
        if dx:
            raise DesktopError(
                "unsupported", "DeskDive scrolls up and down only, not sideways. Nothing was sent."
            )
        if x is not None and y is not None:
            point = self._point(x, y)
        elif self._pointer is not None:
            point = self._pointer
        else:
            raise DesktopError(
                "bad_point", "DeskDive needs a point to scroll at: pass x and y. Nothing was sent."
            )
        await self._guard(expect_window)
        outcome: dict[str, Any] = {}
        if dy:
            # Same sign and unit as ours: wheel steps, positive is up.
            action = {"scroll": {"target": {"point": point}, "delta": dy}}
            outcome = await self._act(action, pointer=point)
        return json.dumps({"scrolled": {"dx": dx, "dy": dy}, "deskdive": outcome})

    async def check_permissions(self) -> dict[str, Any]:
        # DeskDive asks for and checks its own screen and input permissions;
        # TST Desk cannot see them, so its pane has nothing to ask for.
        return {"platform": normalize_cu_platform(self.platform), "all_granted": True}

    async def foreground_window(self) -> dict[str, Any]:
        """The window in front, from a fresh observation. Read-only."""
        monitor = self._frame.monitor_id if self._frame is not None else None
        args = self._capture_args(monitor)
        if self._latest is not None:
            # Unchanged means the same window too: DeskDive's comparison covers it.
            args["since_observation_id"] = self._latest
        if await self._observe(args) is not None:
            self._shown_current = False
        window = self._window or {}
        app, title = window.get("app"), window.get("title")
        return {
            "app": app if isinstance(app, str) else "",
            "title": title if isinstance(title, str) else "",
        }

    async def hit_test(self, x: float, y: float) -> dict[str, Any]:
        raise DesktopError("unsupported", "DeskDive has no accessibility hit test.")

    async def aclose(self) -> None:
        if self._stop_task is not None and not self._stop_task.done():
            # Closing ends the child anyway; a pending stop must not start a new one.
            self._stop_task.cancel()
        await self._client.aclose()

    def _capture_args(self, monitor: str | None) -> dict[str, Any]:
        args: dict[str, Any] = {"max_size": [MAX_EDGE, MAX_EDGE]}
        if monitor is not None:
            args["monitor_id"] = monitor
        return args

    async def _monitor_for(self, display: int | None) -> str | None:
        """Our display index as DeskDive's monitor id, in the order it lists them."""
        if display is None:
            return None
        if not self._monitors:
            # One capture of the whole desktop names the monitors.
            await self._observe(self._capture_args(None))
            self._shown_current = False
        count = len(self._monitors)
        if not 0 <= display < count:
            raise DesktopError(
                "bad_display", f"There is no display {display}; DeskDive lists {count}."
            )
        return self._monitors[display]

    async def _observe(self, args: dict[str, Any]) -> str | None:
        """One ``desktop_observe``: the JPEG's base64, or None when unchanged."""
        meta, image, failed = tool_body(await self._call("desktop_observe", args))
        if failed:
            reason = meta.get("reason") or "no reason given"
            raise DesktopError("cu_error", f"DeskDive could not capture: {reason}")
        observation = meta.get("observation_id")
        if isinstance(observation, int):
            self._latest = observation
        if image is None:
            if meta.get("status") != "unchanged":
                raise DesktopError("cu_error", "DeskDive returned no image")
            return None
        window = meta.get("active_window")
        self._window = window if isinstance(window, dict) else None
        monitors = meta.get("monitors")
        if isinstance(monitors, list):
            self._monitors = [
                m["id"] for m in monitors if isinstance(m, dict) and isinstance(m.get("id"), str)
            ]
        pointer = meta.get("pointer")
        point = pointer.get("point") if isinstance(pointer, dict) else None
        self._pointer = point if isinstance(point, dict) else None
        return image

    def _point(self, x: float, y: float) -> dict[str, float]:
        if self._frame is None:
            raise DesktopError(
                "bad_point",
                "Take a screenshot first: DeskDive places points on the last one. "
                "Nothing was sent.",
            )
        return norm_point(x, y, self._frame.width, self._frame.height)

    async def _guard(self, expect_window: str | None) -> None:
        """Kill-switch, then the focus guard against a fresh read of the window in front."""
        if self.killed:
            raise DesktopError("cu_killed", KILLED)
        if expect_window is None or is_system_surface(expect_window):
            return
        window = await self.foreground_window()
        if not window_matches(expect_window, window["title"], window["app"]):
            raise DesktopError(
                "focus_mismatch",
                f"expected the foreground window to match {expect_window!r}, "
                f"but it is {window['title']!r} ({window['app']}). Nothing was sent.",
            )

    async def _act(
        self, action: dict[str, Any], pointer: dict[str, float] | None = None
    ) -> dict[str, Any]:
        args: dict[str, Any] = {"action": action}
        if pointer is not None:
            args["post_action"] = "client_managed"
        meta, _image, failed = tool_body(await self._call("desktop_act", args))
        if pointer is None and meta.get("status") == "nack":
            # DeskDive refuses an action when the screen moved on since its last
            # capture (a click opened something). Typing and keys do not aim at
            # what the model saw, so catch up with a capture the model is not
            # shown and send it once more. A point action stays refused.
            await self._catch_up()
            meta, _image, failed = tool_body(await self._call("desktop_act", args))
        outcome = act_outcome(meta, failed, self._away)
        if pointer is not None and outcome.get("ran", True):
            self._pointer = pointer
        return outcome

    async def _catch_up(self) -> None:
        """A fresh observation for DeskDive's sake; the model's frame stays as it was."""
        monitor = self._frame.monitor_id if self._frame is not None else None
        await self._observe(self._capture_args(monitor))
        self._shown_current = False

    async def _call(self, name: str, arguments: dict[str, Any]) -> Any:
        if self._restart:
            await self._replace_stopped_child()
        try:
            return await self._client.call_tool(name, arguments)
        except DesktopError as exc:
            cause = await self._pause_cause() if is_paused(exc) else None
            refused = refusal(exc, self._away, cause)
            if self.killed and refused.code == "deskdive_terminated":
                # Stopped from TST Desk: the model hears TST Desk's Stop, not DeskDive's.
                raise DesktopError("cu_killed", KILLED) from exc
            raise refused from exc
        except (FileNotFoundError, PermissionError) as exc:
            raise DesktopError(
                "cu_error",
                f"DeskDive could not be started ({exc.strerror or exc}). Install it, or set "
                "computer_use.command to its full path.",
            ) from exc

    async def _pause_cause(self) -> Any:
        """What paused DeskDive, from ``session_status``; ``None`` when it does not say."""
        try:
            status, _image, failed = tool_body(await self._client.call_tool("session_status", {}))
        except Exception:
            # The refusal already stands; it goes to the model without a reason.
            log.warning("DeskDive session_status failed", exc_info=True)
            return None
        return None if failed else status.get("pause_cause")

    def _away(self) -> str:
        """A sentence for when nobody using TST Desk is at this computer."""
        if self._person_away is None or not self._person_away():
            return ""
        from ..remote_devices import desktop_name

        return (
            " Everyone using TST Desk right now is connected from a phone or another "
            f"computer, not from {desktop_name()}, so nobody may be at that screen to do it."
        )
