"""What the model is told about the browser tools (TD-1710, TD-5471).

Reading and the screenshot are captures (``actuates=False``, Class A);
the rest act on the page. Path and host fields stay empty, so the path
guard never runs for a web page; a local page is a read of its file
(``read_path``, TD-5471). Acting is Class A unless
``computer_use.browser_asks`` is on (rule ``browser-actuation``), and
asks once on a signed-in site (``browser-signed-in-site``). The
descriptions steer to reading text first.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ..browser import KEY_NAMES
from ..browser.address import navigate_read_path
from .registry import Tool, ToolRegistry


def _acts(
    name: str,
    description: str,
    parameters: dict[str, object],
    read_path: Callable[[Mapping[str, Any]], str | None] | None = None,
) -> Tool:
    """A tool that changes the page. ``ask`` stays its declared floor."""
    return Tool(
        name=name,
        description=description,
        parameters=parameters,
        side_effect_class="ask",
        parallel_safe=False,
        mutates=True,
        actuates=True,
        read_path=read_path,
    )


def register_browser_tools(registry: ToolRegistry, *, candidate_selection: bool = False) -> None:
    """Add the browser tools. Call from ``create_registry``.

    ``candidate_selection`` (judgments.candidate_selection, TD-711) adds
    ``browser_pick``: act-by-description through the judgment seam.
    """
    registry.register(
        Tool(
            name="browser_read",
            description=(
                "Read the page as text: URL, title, visible text, and the clickable "
                "elements in view with centre points for browser_click. Use before a screenshot."
            ),
            parameters={"type": "object", "properties": {}},
            side_effect_class="auto",
            parallel_safe=True,
            mutates=False,
            actuates=False,
        )
    )
    registry.register(
        Tool(
            name="browser_screenshot",
            description=(
                "Capture the page as an image, for when the look matters; returns its path."
            ),
            parameters={"type": "object", "properties": {}},
            side_effect_class="auto",
            parallel_safe=True,
            mutates=False,
            actuates=False,
        )
    )
    registry.register(
        _acts(
            "browser_navigate",
            "Open any address in this chat's browser, local files included (a path such as "
            "/Users/me/a.html opens as file://), or go back, forward or reload.",
            {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "go": {"type": "string", "enum": ["back", "forward", "reload"]},
                },
            },
            # TD-5471: a local page is a read of its file, under the folder rules.
            read_path=navigate_read_path,
        )
    )
    registry.register(
        _acts(
            "browser_click",
            "Click a point on the page, in CSS pixels. button defaults to left.",
            {
                "type": "object",
                "properties": {
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "button": {"type": "string", "enum": ["left", "right"]},
                },
                "required": ["x", "y"],
            },
        )
    )
    registry.register(
        _acts(
            "browser_type",
            "Type at the keyboard focus (click a field first), then press key if given. "
            "The typed text is never logged.",
            {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "key": {"type": "string", "enum": list(KEY_NAMES)},
                },
            },
        )
    )
    registry.register(
        _acts(
            "browser_scroll",
            "Scroll the page by CSS pixels: dy>0 down, dx sideways.",
            {
                "type": "object",
                "properties": {
                    "dx": {"type": "integer", "default": 0},
                    "dy": {"type": "integer", "default": 0},
                },
            },
        )
    )
    registry.register(
        Tool(
            name="browser_wait",
            description="Wait timeout_ms, or until a CSS selector matches within it.",
            parameters={
                "type": "object",
                "properties": {
                    "timeout_ms": {"type": "integer", "default": 1000},
                    "selector": {"type": "string"},
                },
            },
            side_effect_class="auto",
            parallel_safe=False,
            mutates=False,
            actuates=False,
        )
    )
    registry.register(
        _acts(
            "browser_sign_in",
            "Sign in on the open page with a saved login: TST Desk types the username "
            "and password, which you never see. login picks one, by site or username.",
            {"type": "object", "properties": {"login": {"type": "string"}}},
        )
    )
    if candidate_selection:
        registry.register(
            _acts(
                "browser_pick",
                "Find an element by description and click it (TD-711). Code "
                "extracts candidate elements as a fixed schema; a judgment "
                "picks the match. Refuses with fallback guidance when nothing "
                "matches confidently — use browser_screenshot + browser_click "
                "then. Prefer this over coordinate guessing on text-rich pages.",
                {
                    "type": "object",
                    "properties": {
                        "target": {
                            "type": "string",
                            "description": "What to click, e.g. 'the sign-in button'",
                        },
                    },
                    "required": ["target"],
                },
            )
        )
