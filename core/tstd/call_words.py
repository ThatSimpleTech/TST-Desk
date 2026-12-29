"""A tool call in plain words, for the card at the end and for an alert (TD-5612).

A command, a file or a site stands there as it is: "Run `npm publish`". Of every other tool
the summary was its name and its arguments as JSON, up to 200 letters of it: nobody who is
asked for a yes on a phone can read that. The list and the approval card show the whole call.

The window's notices say the same (``ui/src/lib/call-words.ts``). Both are tested with
``tests/fixtures/call_words.json``.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

from .late import late_re as re

_CALL = re.compile(r"Call ([\w.-]+)\((.*)\)", re.DOTALL)
_LOOK = "Look at a page in the browser"
_WORDS = {
    "browser_check": _LOOK,
    "browser_click": "Click in the browser",
    "browser_pick": "Click in the browser",
    "browser_read": _LOOK,
    "browser_screenshot": _LOOK,
    "browser_scroll": _LOOK,
    "browser_sign_in": "Sign in on a page in the browser",
    "browser_type": "Type in the browser",
    "browser_wait": _LOOK,
    "consult": "Ask another model",
    "delegate": "Give work to a helper",
    "desktop_click": "Click on your computer",
    "desktop_launch": "Open a program on your computer",
    "desktop_move": "Move the mouse on your computer",
    "desktop_press_keys": "Press keys on your computer",
    "desktop_screenshot": "Look at your screen",
    "desktop_scroll": "Scroll on your computer",
    "desktop_snapshot": "Look at your screen",
    "desktop_type": "Type on your computer",
    "desktop_windows": "Look at your screen",
    "web_search": "Search the web",
    "workflow": "Give work to helpers",
}


def call_words(summary: str) -> str:
    """*summary*, or what its tool does when it would show the arguments as JSON."""
    call = _CALL.fullmatch(summary)
    if call is None:
        return summary
    name = call.group(1)
    if name in _WORDS:
        return _WORDS[name]
    if name == "browser_navigate":
        return f"Open {_host(call.group(2)) or 'a page'} in the browser"
    service, of, tool = name.partition("__")
    if not of and name.startswith("github_"):  # the one that is built in
        service, tool = "GitHub", name.removeprefix("github_")
    if tool:
        return f"Use {_spaced(tool)} of {service}"
    if name.startswith("browser_"):
        return "Use the browser"
    if name.startswith("desktop_"):
        return "Use your computer"
    return f"Use {_spaced(name)}"


def _spaced(name: str) -> str:
    return " ".join(name.replace("_", " ").split())


def _host(arguments: str) -> str:
    try:
        found = json.loads(arguments)
        url = found.get("url") if isinstance(found, dict) else None
        return (urlsplit(url).hostname or "") if isinstance(url, str) else ""
    except ValueError:
        return ""
