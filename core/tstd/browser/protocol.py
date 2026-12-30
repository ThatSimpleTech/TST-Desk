"""Browser computer-use driver contract (TD-1710, TD-5471).

The verbs: navigate, go, click, type, keys, scroll, screenshot, wait,
and reading the page. Path and host rules do not apply. Capture and
reading must never actuate. Implementations must not listen on a socket.
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal, Protocol

from ..screen.frames import png_size as png_size

if TYPE_CHECKING:
    from .page_read import PageRead

GoAction = Literal["back", "forward", "reload"]
#: The keys a driver can press after typing (TST Desk's browser, spec §1).
KEY_NAMES: tuple[str, ...] = (
    "Enter",
    "Tab",
    "Escape",
    "Backspace",
    "Delete",
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "Home",
    "End",
    "PageUp",
    "PageDown",
    "Space",
)
MODIFIER_NAMES: tuple[str, ...] = ("cmd", "shift", "alt", "ctrl")

# 1x1 PNG so CI can exercise screenshot without launching Chrome.
TINY_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwAD"
    "hgGAWjR9awAAAABJRU5ErkJggg=="
)
TINY_PNG = base64.b64decode(TINY_PNG_B64)


class BrowserError(Exception):
    """Typed refusal from a browser driver: no actuation after this.

    Lives here, not under ``tstd.tools``, so importing the driver cannot
    cycle through ``tools/__init__`` → handlers → browser.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class BrowserDriver(Protocol):
    """One page the browser tools act on. Implementations never listen on a socket."""

    async def navigate(self, url: str, read_access: str | None = None) -> dict[str, Any]:
        """Open *url* and return ``url`` / ``title``.

        *read_access* is the folder a local page may read; a driver that
        cannot limit it ignores it.
        """

    async def go(self, action: GoAction) -> dict[str, Any]:
        """Go back, forward or reload, and return ``url`` / ``title``."""

    async def click(self, x: float, y: float, button: str = "left") -> dict[str, Any]:
        """Click at a page point."""

    async def type_text(self, text: str) -> dict[str, Any]:
        """Type at the current focus. The text itself is not returned."""

    async def keys(
        self, text: str | None = None, key: str | None = None, modifiers: Sequence[str] = ()
    ) -> dict[str, Any]:
        """Type *text*, then press *key* (one of ``KEY_NAMES``) with *modifiers*.

        The text itself is not returned.
        """

    async def read_page(self) -> PageRead:
        """The page's text and its clickable elements in view. Never actuates."""

    async def scroll(self, dx: int = 0, dy: int = 0) -> dict[str, Any]:
        """Scroll the page."""

    async def screenshot_png(self) -> bytes:
        """Capture the current page as PNG bytes. Never actuates."""

    async def wait(self, timeout_ms: int = 1000, selector: str | None = None) -> dict[str, Any]:
        """Wait for a timeout and/or a selector."""

    async def hit_test(self, x: float, y: float) -> dict[str, Any]:
        """Observe the node at a CSS-pixel point. Never actuates."""

    async def extract_candidates(self) -> list[dict[str, Any]]:
        """Visible interactive elements as ``normalize_hit``-shaped nodes.

        The candidate source for judgment-based selection (TD-711): code
        owns the extraction; the fixed schema — tag, role, name, box — is
        the isolation boundary, so no page text, HTML, or URL crosses it.
        """

    async def current_url(self) -> str:
        """The address the page shows, or "" when none is open. Opens nothing."""

    async def aclose(self) -> None:
        """Release a live browser if this driver owns one."""


def scripted_hit_node(x: float, y: float) -> dict[str, Any]:
    """CI / mock node for Design mode. Capture never actuates."""
    ix, iy = int(x), int(y)
    return {
        "xpath": f"//*[@data-mock-point='{ix},{iy}']",
        "role": "button",
        "attributes": {"id": "mock-target", "data-x": str(ix), "data-y": str(iy)},
        "box": {"x": x - 20.0, "y": y - 10.0, "width": 80.0, "height": 24.0},
        "styles": {"display": "inline-block", "font-size": "14px"},
    }


def _as_float(value: object, default: float) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return default
    return default


def _as_str_map(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, str] = {}
    for key, item in value.items():
        if isinstance(key, str) and item is not None:
            out[key] = str(item)
    return out


def normalize_hit(raw: object, x: float, y: float) -> dict[str, Any]:
    """Coerce a driver hit into xpath / role / attributes / box / styles."""
    data: dict[str, Any] = raw if isinstance(raw, dict) else {}
    box_raw = data.get("box")
    if isinstance(box_raw, dict):
        box = {
            "x": _as_float(box_raw.get("x"), x),
            "y": _as_float(box_raw.get("y"), y),
            "width": _as_float(box_raw.get("width"), 0.0),
            "height": _as_float(box_raw.get("height"), 0.0),
        }
    else:
        box = {"x": x, "y": y, "width": 0.0, "height": 0.0}
    xpath = data.get("xpath")
    role = data.get("role")
    return {
        "xpath": xpath if isinstance(xpath, str) else None,
        "role": role if isinstance(role, str) else None,
        "attributes": _as_str_map(data.get("attributes")),
        "box": box,
        "styles": _as_str_map(data.get("styles")),
    }
