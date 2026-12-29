"""Keys and presses as the browser's control protocol wants them (TD-5591)."""

from __future__ import annotations

import sys
from collections.abc import Iterator, Sequence
from typing import Any

from .protocol import KEY_NAMES, MODIFIER_NAMES, BrowserError

#: Named keys: what the page sees as ``key`` and ``code``, the old number, the text.
_KEYS: dict[str, tuple[str, str, int, str]] = {
    "Enter": ("Enter", "Enter", 13, "\r"),
    "Tab": ("Tab", "Tab", 9, ""),
    "Escape": ("Escape", "Escape", 27, ""),
    "Backspace": ("Backspace", "Backspace", 8, ""),
    "Delete": ("Delete", "Delete", 46, ""),
    "ArrowUp": ("ArrowUp", "ArrowUp", 38, ""),
    "ArrowDown": ("ArrowDown", "ArrowDown", 40, ""),
    "ArrowLeft": ("ArrowLeft", "ArrowLeft", 37, ""),
    "ArrowRight": ("ArrowRight", "ArrowRight", 39, ""),
    "Home": ("Home", "Home", 36, ""),
    "End": ("End", "End", 35, ""),
    "PageUp": ("PageUp", "PageUp", 33, ""),
    "PageDown": ("PageDown", "PageDown", 34, ""),
    "Space": (" ", "Space", 32, " "),
}
#: As other tools spell them.
_ALSO = {
    "control": "ctrl",
    "command": "cmd",
    "meta": "cmd",
    "option": "alt",
    "esc": "Escape",
    "return": "Enter",
}
_BITS = {"alt": 1, "ctrl": 2, "cmd": 4, "shift": 8}
#: What a Mac's system does with cmd and a letter; without a window nobody does it.
_MAC_COMMANDS = {
    "a": "selectAll",
    "c": "copy",
    "v": "paste",
    "x": "cut",
    "z": "undo",
}


def _parts(key: str) -> tuple[str, str, int, str]:
    if key in _KEYS:
        return _KEYS[key]
    upper = key.upper()
    if len(upper) == 1 and upper.isascii() and upper.isalnum():
        code = f"Digit{upper}" if upper.isdigit() else f"Key{upper}"
        return key, code, ord(upper), key
    return key, "", 0, key


def key_events(
    key: str, modifiers: Sequence[str] = (), *, mac: bool = sys.platform == "darwin"
) -> Iterator[dict[str, Any]]:
    """Down and up of one key: a name of ``KEY_NAMES`` or a single letter."""
    bits = sum(_BITS[name] for name in modifiers)
    if "shift" in modifiers and len(key) == 1:
        key = key.upper()
    name, code, number, text = _parts(key)
    event: dict[str, Any] = {
        "key": name,
        "code": code,
        "windowsVirtualKeyCode": number,
        "nativeVirtualKeyCode": number,
        "modifiers": bits,
    }
    # With ctrl or cmd held a letter is a command, not text.
    writes = text and not bits & (_BITS["ctrl"] | _BITS["cmd"] | _BITS["alt"])
    down = {**event, "type": "keyDown" if writes else "rawKeyDown"}
    if writes:
        down |= {"text": text, "unmodifiedText": text}
    if mac and "cmd" in modifiers and key.lower() in _MAC_COMMANDS:
        down["commands"] = [_MAC_COMMANDS[key.lower()]]
    yield down
    yield {**event, "type": "keyUp"}


def text_events(text: str) -> Iterator[dict[str, Any]]:
    """Every letter of *text* as a press of its own, so that the page's handlers run."""
    for letter in text.replace("\r\n", "\n").replace("\r", "\n"):
        if letter == "\n":
            yield from key_events("Enter")
        elif letter == "\t":
            yield from key_events("Tab")
        else:
            yield from key_events(letter)


def parse_key(combination: str) -> tuple[str, tuple[str, ...]]:
    """``"ctrl+shift+K"`` as the key and what is held with it.

    Raises:
        BrowserError: ``bad_request`` for a key there is no such name for.
    """
    *held, key = combination.split("+") if combination != "+" else ["+"]
    if not key and held:  # "ctrl++"
        key = "+"
        held = held[:-1]
    names = {name.lower(): name for name in KEY_NAMES} | _ALSO
    key = key if len(key) == 1 else names.get(key.strip().lower(), "")
    modifiers = tuple(_ALSO.get(name.strip().lower(), name.strip().lower()) for name in held)
    known = len(key) == 1 or key in KEY_NAMES
    if not known or any(name not in MODIFIER_NAMES for name in modifiers):
        raise BrowserError(
            "bad_request",
            f"There is no key {combination!r}. A key is one letter or one of "
            f"{', '.join(KEY_NAMES)}, with {', '.join(MODIFIER_NAMES)} before it, as in ctrl+A.",
        )
    return key, modifiers
