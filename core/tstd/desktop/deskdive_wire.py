"""DeskDive's wire format: points, key chords, and its blocked states.

Read from DeskDive 0.4.2 (MIT OR Apache-2.0); no code of it is copied here.
A point is 0..1 of the observation it captured, each axis running from the
first pixel to the last (``x / (width - 1)``). A key chord is a list of
names, modifiers first. A call it will not run comes back as JSON-RPC error
-32001 (``data.state`` says why) or -32002 (another controller has it). What
paused it is not in that error: ``session_status`` has it as ``pause_cause``.
"""

from __future__ import annotations

import io
import json
from collections.abc import Callable
from typing import Any

from .protocol import DesktopError
from .stdio_mcp import McpRpcError

BLOCKED = -32001
BUSY = -32002
INVALID = -32602

#: Our combo names whose DeskDive name differs. ``delete`` is the key that
#: erases to the left, as tst-cu-mcp has it; ``forward_delete`` is Delete.
_KEYS: dict[str, str] = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "alt": "Alt",
    "option": "Alt",
    "shift": "Shift",
    "win": "Super",
    "super": "Super",
    "fn": "Fn",
    "return": "Enter",
    "enter": "Enter",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "space": "Space",
    "backspace": "Backspace",
    "delete": "Backspace",
    "forward_delete": "Delete",
    "home": "Home",
    "end": "End",
    "pageup": "PageUp",
    "pagedown": "PageDown",
    "insert": "Insert",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "minus": "-",
    "equal": "=",
    "leftbracket": "[",
    "rightbracket": "]",
    "backslash": "\\",
    "semicolon": ";",
    "quote": "'",
    "comma": ",",
    "period": ".",
    "slash": "/",
    "grave": "`",
    **{f"f{n}": f"F{n}" for n in range(1, 25)},
}


def chord(combo: str, platform: str) -> list[str]:
    """``'ctrl+s'`` as DeskDive's ``["Ctrl", "s"]``.

    ``cmd`` is Command on macOS and Ctrl elsewhere, as tst-cu-mcp has it, so
    ``cmd+c`` copies everywhere. A name not listed goes through as typed and
    DeskDive judges it.
    """
    parts = [part.strip().lower() for part in combo.split("+") if part.strip()]
    if not parts:
        raise DesktopError("cu_error", "empty key combo")
    names: list[str] = []
    for part in parts:
        if part in ("cmd", "command"):
            names.append("Cmd" if platform == "darwin" else "Ctrl")
        else:
            names.append(_KEYS.get(part, part))
    return names


def norm_point(x: float, y: float, width: int, height: int) -> dict[str, float]:
    """A pixel of the model's last screenshot as a DeskDive point."""
    if not (0 <= x <= width and 0 <= y <= height):
        raise DesktopError(
            "bad_point",
            f"({x:g}, {y:g}) is outside the last screenshot ({width}x{height}). Nothing was sent.",
        )
    return {"x": min(1.0, x / max(width - 1, 1)), "y": min(1.0, y / max(height - 1, 1))}


def jpeg_to_png(jpeg: bytes) -> tuple[bytes, int, int]:
    """DeskDive sends JPEG; everything after the driver expects PNG."""
    from PIL import Image

    with Image.open(io.BytesIO(jpeg)) as img:
        frame = img if img.mode in ("RGB", "L") else img.convert("RGB")
        out = io.BytesIO()
        frame.save(out, format="PNG")
        return out.getvalue(), img.width, img.height


def tool_body(result: Any) -> tuple[dict[str, Any], str | None, bool]:
    """A ``tools/call`` result as (its JSON text block, image data, isError)."""
    meta: dict[str, Any] = {}
    image: str | None = None
    failed = False
    if isinstance(result, dict):
        failed = result.get("isError") is True
        for block in result.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "image" and isinstance(block.get("data"), str):
                image = block["data"]
            elif block.get("type") == "text" and not meta:
                try:
                    parsed: Any = json.loads(str(block.get("text", "")))
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    meta = parsed
    return meta, image, failed


def _nobody_away() -> str:
    return ""


Away = Callable[[], str]

#: DeskDive's ``pause_cause`` in plain words. Only the first two are a person's doing.
_PAUSE_CAUSES: dict[str, str] = {
    "operator": "the person paused it, or canceled an action it was holding",
    "physical_takeover": "the person used the mouse or keyboard",
    "external_input": "it saw mouse or keyboard input from another program",
    "monitor_lost": "it lost its watch on the mouse and keyboard; no person paused it",
    "no_progress": "its own check found that recent actions changed nothing; no person paused it",
}
#: The reasons inside ``{"review": ...}``: an action it held for a Confirm, then dropped.
_REVIEW_CAUSES: dict[str, str] = {
    "focus_changed": "the app or window in front changed",
    "display_changed": "the display's size or layout changed",
    "target_changed": "what the action pointed at changed",
    "evidence_unavailable": "it could not get a fresh picture of the screen",
    "expired": "nobody answered in time",
    "withdrawn": "the action was withdrawn",
    "authority_lost": "the permission it was given no longer held",
    "entry_blocked": "it does not type into a protected field",
}


def pause_reason(cause: Any) -> str:
    """Why DeskDive is paused, for the model. Never blames a person it did not name."""
    if isinstance(cause, str) and cause in _PAUSE_CAUSES:
        return _PAUSE_CAUSES[cause]
    if isinstance(cause, dict) and "review" in cause:
        held = "it was holding an action for someone to confirm and dropped it"
        why = _REVIEW_CAUSES.get(str(cause["review"]))
        return f"{held}: {why}" if why is not None else held
    if isinstance(cause, str) and cause.isidentifier():
        # A cause newer than this list: DeskDive's own word for it.
        return f"the reason it gives is {cause.replace('_', ' ')!r}"
    return "it did not say why"


def is_paused(exc: DesktopError) -> bool:
    """Whether *exc* is DeskDive refusing a call because it is paused."""
    return (
        isinstance(exc, McpRpcError)
        and exc.rpc_code == BLOCKED
        and isinstance(exc.data, dict)
        and exc.data.get("state") == "paused"
    )


def refusal(exc: DesktopError, away: Away = _nobody_away, cause: Any = None) -> DesktopError:
    """DeskDive's blocked and busy replies as plain refusals the model can act on.

    Nothing ran in any of these. *away* gives a sentence to add where a
    person has to be at that computer's screen (empty when that is fine).
    *cause* is DeskDive's ``pause_cause``, when it is paused and gave one.
    """
    code = exc.rpc_code if isinstance(exc, McpRpcError) else None
    data = exc.data if isinstance(exc, McpRpcError) else None
    if code == BUSY:
        return DesktopError(
            "deskdive_busy",
            "Nothing was done: another controller is using DeskDive on this computer right "
            "now. Do not keep trying. Tell the person, and act again once the desktop is free.",
        )
    if code == INVALID:
        return DesktopError("cu_error", f"DeskDive rejected the request: {exc.message}")
    if code != BLOCKED:
        return exc
    state = data.get("state") if isinstance(data, dict) else None
    if state == "paused":
        text = (
            f"Nothing was done: DeskDive is paused on this computer ({pause_reason(cause)}). "
            "Do not try again. Tell the person, and go on only after they resume DeskDive."
        )
    elif state == "terminated":
        text = (
            "Nothing was done: DeskDive has been stopped on this computer. Do not try again. "
            "Tell the person; it works again after they press Resume in DeskDive."
        )
    elif state == "editing":
        text = (
            "Nothing was done: the person is typing a command into DeskDive on this computer. "
            "Do not try again now. Tell the person, and go on when they have finished."
        )
    elif state == "reviewing":
        text = (
            "Nothing was done: DeskDive is waiting for someone at this computer's screen to "
            "press Confirm or Cancel on an earlier action. Do not try again. Ask the person to "
            "answer it there, then take a screenshot to see what happened." + away()
        )
    else:
        text = f"Nothing was done: DeskDive's session is {state or 'blocked'}. Tell the person."
    return DesktopError(f"deskdive_{state}" if state else "deskdive_blocked", text)


def awaiting_confirmation(away: Away = _nobody_away) -> dict[str, Any]:
    """The result of an action DeskDive holds for a person to confirm."""
    return {
        "status": "awaiting_confirmation",
        "ran": False,
        "message": (
            "DeskDive is holding this action until someone at this computer's screen presses "
            "Confirm; DeskDive cancels it if nobody does soon. It has not run yet. Do not send "
            "it again. Ask the person to press Confirm there, then take a screenshot to see "
            "the result." + away()
        ),
    }


def act_outcome(meta: dict[str, Any], failed: bool, away: Away = _nobody_away) -> dict[str, Any]:
    """A ``desktop_act`` reply as what the model should know; raises when nothing ran."""
    status = meta.get("status")
    reason = meta.get("reason")
    if status == "reviewing":
        return awaiting_confirmation(away)
    if status == "nack":
        raise DesktopError(
            "deskdive_stale",
            f"Nothing was done: DeskDive says the screen changed since your last screenshot "
            f"({reason}). Take a new screenshot, then act on it.",
        )
    if failed or status == "failed":
        raise DesktopError("cu_error", f"DeskDive could not do it: {reason or 'no reason given'}")
    if status == "planned":
        return {
            "status": "planned",
            "ran": False,
            "message": "DeskDive is set to plan actions without doing them, so nothing ran.",
        }
    return {key: meta[key] for key in ("status", "reason") if key in meta}
