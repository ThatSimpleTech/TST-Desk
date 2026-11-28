"""Denied apps for the pointer, keyboard and screenshot (CU-02).

The deny list used to reach only the app-scoped accessibility tools. The
pointer, keyboard and screenshot tools the default engine drives never read
it, so a denied password manager could be captured, clicked and typed into.

Every action checks here last, right before the OS is touched, so the
answer is the one true at the moment of acting:

* a pointer action refuses when the topmost window under its point belongs
  to a denied app, whether or not that window is in front;
* a key action refuses when the window in front is denied;
* a screenshot blacks out every part of a denied app's windows that shows.

A window matches a deny entry the way the daemon's front-window check does:
a case-insensitive substring of its process name or its title (a digit-only
entry is a pid). When the list is not empty and the platform cannot say
which windows are where (Wayland), the action is refused rather than guessed.
"""

from __future__ import annotations

from io import BytesIO
from typing import Any

from tst_cu_mcp import safety
from tst_cu_mcp.apps import AppAccessError
from tst_cu_mcp.focus import WindowInfo


class DeniedAppError(AppAccessError):
    """An action or capture that would reach a denied app."""


def denied_list() -> tuple[str, ...]:
    return tuple(name for name in safety.active_config().denied_apps if name.strip())


def window_is_denied(window: WindowInfo, denied: tuple[str, ...]) -> bool:
    for entry in denied:
        raw = entry.strip()
        if raw.isdigit():
            if window.pid and int(raw) == window.pid:
                return True
            continue
        folded = raw.casefold()
        if folded in window.process.casefold() or folded in window.title.casefold():
            return True
    return False


def _contains(window: WindowInfo, x: float, y: float) -> bool:
    px, py = round(x), round(y)
    return window.x <= px < window.x + window.width and window.y <= py < window.y + window.height


def _windows() -> list[WindowInfo] | None:
    from tst_cu_mcp.backends import get_backend

    lister = getattr(get_backend(), "visible_windows", None)
    return lister() if callable(lister) else None


def _refusal(window: WindowInfo, what: str) -> DeniedAppError:
    shown = window.process or window.title or f"pid {window.pid}"
    return DeniedAppError(
        f"{shown} is on the denied apps list in Settings, so the agent may not {what} "
        "it. Nothing was sent. Tell the person; do not try another way."
    )


def refuse_at(x: float, y: float, what: str = "click, scroll or point at") -> None:
    """Refuse when a denied app's window is what a pointer at ``(x, y)`` reaches.

    Walks the windows front to back: a denied window under the point
    refuses, covering or not; the first covering window that is not denied
    ends the walk. Where the platform can also say which window the OS
    itself would hit (it sees through click-through windows a rectangle
    cannot), a denied answer there refuses too.
    """
    denied = denied_list()
    if not denied:
        return
    windows = _windows()
    if windows is None:
        raise DeniedAppError(
            "The denied apps list is not empty and this desktop cannot say which app "
            "is under the pointer, so nothing was sent."
        )
    for window in windows:
        if not _contains(window, x, y):
            continue
        if window_is_denied(window, denied):
            raise _refusal(window, what)
        if window.covers:
            break
    hit = _os_hit(x, y)
    if hit is not None and window_is_denied(hit, denied):
        raise _refusal(hit, what)


def _os_hit(x: float, y: float) -> WindowInfo | None:
    from tst_cu_mcp.backends import get_backend

    probe = getattr(get_backend(), "window_under_point", None)
    return probe(x, y) if callable(probe) else None


def refuse_under_pointer(what: str) -> None:
    """``refuse_at`` the pointer's own position; reads it only when needed."""
    if not denied_list():
        return
    from tst_cu_mcp.backends import get_backend

    x, y = get_backend().cursor_position()
    refuse_at(x, y, what)


def refuse_foreground() -> None:
    """Refuse a key action when the window in front is denied, or unknown."""
    denied = denied_list()
    if not denied:
        return
    from tst_cu_mcp.focus import foreground_window

    window = foreground_window()
    if not (window.process or window.title or window.pid):
        raise DeniedAppError(
            "The denied apps list is not empty and the window in front could not be "
            "read, so no keys were sent."
        )
    if window_is_denied(window, denied):
        raise _refusal(window, "type into")


def windows_for_capture() -> list[WindowInfo] | None:
    """The window list just before a grab; ``None`` when nothing is denied.

    Raises when the list is not empty and the desktop cannot list windows.
    """
    denied = denied_list()
    if not denied:
        return None
    windows = _windows()
    if windows is None:
        raise DeniedAppError(
            "The denied apps list is not empty and this desktop cannot say where each "
            "app's windows are, so no screenshot was taken."
        )
    return windows


def redact(
    raw_png: bytes,
    region: tuple[int, int, int, int],
    before: list[WindowInfo] | None = None,
) -> bytes:
    """Black out what shows of denied apps' windows in a capture of ``region``.

    ``region`` is the capture's (x, y, width, height) in global points; the
    image may be larger (HiDPI), so window boxes are scaled to its pixels.
    Windows are painted back to front: a covering window that is not denied
    keeps its own pixels, a denied one goes black, and a window that does
    not cover changes nothing unless it is denied. The list is read again
    after the grab and both masks are applied, so a window that moved
    during the grab is blacked out where it was and where it is.
    """
    denied = denied_list()
    if not denied:
        return raw_png
    after = _windows()
    if after is None:
        raise DeniedAppError(
            "The denied apps list is not empty and this desktop cannot say where each "
            "app's windows are, so no screenshot was taken."
        )
    listings = [after] if before is None else [before, after]
    if not any(window_is_denied(w, denied) for listing in listings for w in listing):
        return raw_png
    from PIL import Image, ImageChops

    with Image.open(BytesIO(raw_png)) as img:
        frame = img.convert("RGB")
    mask = Image.new("1", frame.size, 0)
    for listing in listings:
        mask = ImageChops.logical_or(mask, _mask(frame.size, region, listing, denied))
    frame.paste((0, 0, 0), (0, 0, frame.width, frame.height), mask)
    out = BytesIO()
    frame.save(out, format="PNG")
    return out.getvalue()


def _mask(
    size: tuple[int, int],
    region: tuple[int, int, int, int],
    windows: list[WindowInfo],
    denied: tuple[str, ...],
) -> Any:
    from PIL import Image, ImageDraw

    rx, ry, rw, rh = region
    sx = size[0] / rw if rw else 1.0
    sy = size[1] / rh if rh else 1.0
    mask = Image.new("1", size, 0)
    draw = ImageDraw.Draw(mask)
    for window in reversed(windows):
        is_denied = window_is_denied(window, denied)
        if not is_denied and not window.covers:
            continue
        box = (
            round((window.x - rx) * sx),
            round((window.y - ry) * sy),
            round((window.x + window.width - rx) * sx) - 1,
            round((window.y + window.height - ry) * sy) - 1,
        )
        if box[2] < 0 or box[3] < 0 or box[0] >= size[0] or box[1] >= size[1]:
            continue
        draw.rectangle(box, fill=1 if is_denied else 0)
    return mask
