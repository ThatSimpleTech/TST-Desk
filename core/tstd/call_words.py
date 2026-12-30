"""A tool call in plain words, for the card at the end and for an alert (TD-5612).

A command, a file or a site stands there as it is: "Run `npm publish`". Of every other tool
the summary was its name and its arguments as JSON, up to 200 letters of it: nobody who is
asked for a yes on a phone can read that. The list and the approval card show the whole call.

An alert has Approve on it as well, and a yes counts for what was shown. So there each argument
stands below the words, on a line of its own, when a person can read all of them there
(:func:`with_arguments`).

The window's notices say the same (``ui/src/lib/call-words.ts``). Both are tested with
``tests/fixtures/call_words.json``, and the lines with ``alert_buttons.json``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from .late import late_re as re
from .logging import REDACTED, redact_secrets
from .named_secrets import name_words, names_secret, without_named_secrets
from .reveal import has_hidden

#: What a banner shows without being opened: about two lines, as in the window, or so many
#: short ones. Under a text that is cut stands no Approve.
WHOLE_CHARS = 100
_MOST_LINES = 4

#: With who asks in front, when that is a helper (``tools.delegate.worker_summary``).
_CALL = re.compile(
    r"((?:Check|Worker)(?: \d+| \"[^\"\n]*\")?(?: \(research\))?: )?"
    r"Call ([\w.-]+)\((.*)\)( in its worktree)?",
    re.DOTALL,
)
_LOOK = "Look at a page in the browser"
#: For a tool of the app's that has no words of its own here.
_BROWSER = "Use the browser"
_COMPUTER = "Use your computer"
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
    who, name, arguments, where = call.groups()
    return f"{who or ''}{_tool_words(name, arguments)}{where or ''}"


def _tool_words(name: str, arguments: str) -> str:
    if name in _WORDS:
        return _WORDS[name]
    if name == "browser_navigate":
        return f"Open {_host(arguments) or 'a page'} in the browser"
    service, of, tool = name.partition("__")
    if not of and name.startswith("github_"):  # the one that is built in
        service, tool = "GitHub", name.removeprefix("github_")
    if tool:
        return f"Use {_spaced(tool)} of {service}"
    if name.startswith("browser_"):
        return _BROWSER
    if name.startswith("desktop_"):
        return _COMPUTER
    return f"Use {_spaced(name)}"


#: A word in the name of an argument that says nothing to a person: a part of a page or a place
#: on it, and what only a program knows.
_NO_MEANING = frozenset(
    ("coordinate", "coordinates", "dx", "dy", "id", "ids", "ref", "selector", "uuid", "x", "y")
)
#: What it types may be a password (:mod:`tstd.tools.typed_text`).
_TYPES = re.compile(r"(?:browser|desktop)_type|(?:.*__)?type_text")


def with_arguments(summary: str, arguments: Mapping[str, Any]) -> str | None:
    """The words, and below them each argument as ``name: value``: all that the call does.

    None where a person could not read all of it in an alert: something is long, was taken out,
    is nested, or says nothing to them.
    """
    call = _CALL.fullmatch(summary)
    if call is None or _TYPES.fullmatch(call.group(2)):
        return None
    navigates = call.group(2) == "browser_navigate"
    if _tool_words(call.group(2), "") in (_BROWSER, _COMPUTER):
        return None  # they don't say what it does
    lines = [call_words(summary)]
    for name, value in arguments.items():
        shown = _shown(name, value)
        if shown is None:
            return None
        lines.append(f"{'address' if navigates and name == 'url' else _spaced(name)}: {shown}")
    text = "\n".join(lines)
    return text if len(lines) <= _MOST_LINES and length(text) <= WHOLE_CHARS else None


def _shown(name: str, value: Any) -> str | None:
    """*value* as a person reads it on one line, or None when they can't."""
    if names_secret(name) or _NO_MEANING.intersection(name_words(name)):
        return None
    if re.search(r"[\r\n]", f"{name}{value}") or has_hidden(f"{name}{value}"):
        return None
    if isinstance(value, bool | int | float):
        return json.dumps(value).removesuffix(".0")
    if not isinstance(value, str) or value != value.strip() or REDACTED in value:
        return None
    return value or '""' if without_named_secrets(redact_secrets(value)) == value else None


def length(text: str) -> int:
    """The length as the window and the phone count it, in UTF-16 units."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _spaced(name: str) -> str:
    return " ".join(name.replace("_", " ").split())


def _host(arguments: str) -> str:
    try:
        found = json.loads(arguments)
        url = found.get("url") if isinstance(found, dict) else None
        return (urlsplit(url).hostname or "") if isinstance(url, str) else ""
    except ValueError:
        return ""
