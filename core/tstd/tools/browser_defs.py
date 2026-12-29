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
from pathlib import Path
from typing import Any

from ..browser import KEY_NAMES
from ..browser.address import navigate_read_path
from ..page_checks import CHECK
from .browser_check import check_read_path, paths_in
from .registry import Tool, ToolRegistry

_TEXT = {"type": "string"}
_NUMBER_OR_TEXT = {"anyOf": [{"type": "number"}, {"type": "string"}]}


def _acts(
    name: str,
    description: str,
    parameters: dict[str, object],
    read_path: Callable[[Mapping[str, Any]], str | None] | None = None,
    paths_in: Callable[[Mapping[str, Any], Path], dict[str, Any]] | None = None,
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
        paths_in=paths_in,
    )


def _browser_check() -> Tool:
    return _acts(
        CHECK,
        "Look at a page in a real browser; use this instead of writing a browser script. One "
        "call opens it at each size, does the steps there, and returns pictures, the page's own "
        "errors and what your code gave back. A file needs no server. An animated or 3D page "
        "draws late: wait for a sign that it is ready before a picture. The page stays open for "
        "the next calls of this turn, also those of the other browser tools.",
        {
            "type": "object",
            "properties": {
                "open": {
                    **_TEXT,
                    "description": "File, folder with an index.html, or address (localhost:3000, "
                    "or one from an earlier answer exactly as it stood there). Opens it anew; "
                    "left out: go on with the open page",
                },
                "folder": {
                    **_TEXT,
                    "description": "What a page from the disk can read; default: its own folder. "
                    "Give a wider one when files from ../ are missing, a hidden one (.output) "
                    "too. Hidden files in it stay back",
                },
                "sizes": {
                    "type": "array",
                    "items": _TEXT,
                    "description": '["1280x720", "390x844"]; under 600 wide it is a phone',
                },
                "steps": {
                    "type": "array",
                    "description": "One thing each. None: one picture per size",
                    "items": {
                        "type": "object",
                        "properties": {
                            "click": {**_TEXT, "description": 'Visible text, selector or "x,y"'},
                            "type": {**_TEXT, "description": "Text at the focus"},
                            "key": {**_TEXT, "description": "Enter, ctrl+A"},
                            "scroll": {**_NUMBER_OR_TEXT, "description": "Pixels down, or to what"},
                            "wait": {
                                **_NUMBER_OR_TEXT,
                                "description": "ms, or until a selector matches or code is true",
                            },
                            "run": {**_TEXT, "description": "Code; its value comes back"},
                            "expect": {
                                **_TEXT,
                                "description": "Code that must be true, or the check has failed",
                            },
                            "picture": {**_TEXT, "enum": ["window", "page"]},
                        },
                    },
                },
                "timeout_secs": {"type": "integer", "default": 120},
            },
        },
        read_path=check_read_path,
        paths_in=paths_in,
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
    registry.register(_browser_check())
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
