"""Desktop computer-use driver contract (TD-3301).

Path and host rules do not apply to these tools. The focus guard
(``expect_window``) and the process-wide kill-switch do. Capture must
never move a pointer.
"""

from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from ..cu_agents import CuAgent

# 1x1 PNG so CI can exercise screenshot without a display.
TINY_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwAD"
    "hgGAWjR9awAAAABJRU5ErkJggg=="
)
TINY_PNG = base64.b64decode(TINY_PNG_B64)


class DesktopError(Exception):
    """Typed refusal from a desktop driver: no actuation after this.

    Lives here, not under ``tstd.tools``, so importing the driver cannot
    cycle through ``tools/__init__`` → handlers → desktop.
    """

    PERMISSION_DENIED = "permission_denied"
    UIPI = "uipi"
    SECURE_DESKTOP = "secure_desktop"
    WAYLAND = "wayland"
    # First-run / Settings reopen: TCC deny or a Windows integrity refuse.
    REOPEN_CODES = frozenset({PERMISSION_DENIED, UIPI, SECURE_DESKTOP})

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def unchanged_screenshot(frame: int | None) -> str:
    """A screenshot body with no pixels: the model's last image still holds."""
    return json.dumps({"unchanged": True, "frame": frame})


def unchanged_note(raw: str) -> str | None:
    """The model's text for an :func:`unchanged_screenshot` body, else ``None``."""
    try:
        body: Any = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(body, dict) or body.get("unchanged") is not True:
        return None
    frame = body.get("frame")
    shown = f" (frame {frame})" if isinstance(frame, int) else ""
    return (
        f"The screen was captured again just now and is the same as your last screenshot{shown}, "
        "so the picture is not sent again. This counts as looking at the screen. To get the "
        "picture anyway, call desktop_screenshot with fresh: true."
    )


def window_matches(expected: str, title: str, app: str) -> bool:
    """Case-insensitive substring against title or process name.

    Same policy as ``tst_cu_mcp.focus.window_matches``: a volatile browser
    title still matches ``chrome``. Empty *expected* matches nothing —
    that is almost always an unset variable, not a request to skip the
    guard.
    """
    needle = expected.strip().casefold()
    if not needle:
        return False
    return needle in title.casefold() or needle in app.casefold()


# Mirrors tst_cu_mcp.focus.SYSTEM_SURFACES (TD-4836): surfaces that float
# above apps and never take foreground focus, so the guard cannot apply.
# Exact match after case-folding, never substring — "docker" is not the Dock.
SYSTEM_SURFACES = frozenset(
    {
        "dock",
        "menu bar",
        "control center",
        "notification center",
        "mission control",
        "launchpad",
        "spotlight",
    }
)


def is_system_surface(expected: str) -> bool:
    """True when *expected* names a system surface the focus guard skips."""
    return expected.strip().casefold() in SYSTEM_SURFACES


class DesktopDriver(Protocol):
    """Capture and actuation. Implementations must not bind a socket."""

    def set_killed(self, killed: bool) -> None:
        """Engage or clear the kill-switch. Screenshot still runs."""

    async def set_overlay_session(self, active: bool, session: str = "") -> None:
        """Open or close one session's real-display ring episode (TD-3407, TD-5226)."""

    async def agent_color(self, agent: CuAgent) -> str | None:
        """Name a session's agent; its cursor color, or None (TD-5227)."""

    async def screenshot(
        self, display: int | None = None, *, unchanged_ok: bool = False, fresh: bool = False
    ) -> str:
        """Return a JSON object with ``png_base64`` (and size if known).

        With ``unchanged_ok`` (a screenshot the model will see), a driver may
        instead return :func:`unchanged_screenshot` when the screen matches
        the last image it returned to such a call. Such images carry their
        ``frame`` number. Without it, the result always has pixels. ``fresh``
        (the model asked for the picture itself) has pixels too, and counts
        as the last image the model saw.
        """

    async def move(self, x: float, y: float, expect_window: str | None = None) -> str:
        """Move the pointer. Refuses on kill-switch or focus mismatch."""

    async def click(
        self,
        x: float,
        y: float,
        button: str = "left",
        count: int = 1,
        expect_window: str | None = None,
    ) -> str:
        """Click at a point."""

    async def type_text(self, text: str, expect_window: str | None = None) -> str:
        """Type at the current focus. The text itself is not returned."""

    async def press_keys(self, combo: str, expect_window: str | None = None) -> str:
        """Press a key or chord (e.g. ``'ctrl+s'``, ``'return'``, ``'alt+tab'``)."""

    async def scroll(
        self,
        dx: int = 0,
        dy: int = 0,
        x: float | None = None,
        y: float | None = None,
        expect_window: str | None = None,
    ) -> str:
        """Scroll; optional move to *x*, *y* first."""

    async def check_permissions(self) -> dict[str, Any]:
        """Probe capture/input status. Must not prompt or hang."""

    async def foreground_window(self) -> dict[str, Any]:
        """App and title of the window in front. Read-only.

        ``app`` is the process name. Action tools read this after
        ``settle_ms`` so the model does not need a second call (TD-4847).
        """

    async def hit_test(self, x: float, y: float) -> dict[str, Any]:
        """Observe the AX / UIA / AT-SPI node at a frame pixel. Never actuates.

        Kill-switch must not block this — same contract as screenshot.
        """

    async def aclose(self) -> None:
        """Reap a sidecar if this driver owns one."""


def scripted_ax_hit_node(x: float, y: float) -> dict[str, Any]:
    """CI / mock desktop node for Design mode (TD-3406). Capture never actuates."""
    ix, iy = int(x), int(y)
    return {
        "xpath": None,
        "role": "AXButton",
        "attributes": {
            "AXTitle": "Mock",
            "AXIdentifier": "mock-target",
            "data-x": str(ix),
            "data-y": str(iy),
        },
        "box": {"x": x - 20.0, "y": y - 10.0, "width": 80.0, "height": 24.0},
        "styles": {},
    }
