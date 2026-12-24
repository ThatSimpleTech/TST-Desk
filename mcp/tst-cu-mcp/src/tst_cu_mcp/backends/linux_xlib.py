"""Opening an X11 connection that cannot end the process (TD-5539).

Xlib ends the program it runs in on two occasions. A failed request, such as
reading the title of a window that has just closed, goes to the error handler,
and the default one exits. A lost connection (the X server ended, a logout)
goes to the IO error handler and then to the connection's exit handler, and
each of those exits. The packaged Linux app runs these backends inside its
engine, so either occasion stopped every chat.

:func:`open_display` is how every connection here is opened. A failed request
then returns its failure to the caller, who already reads it. After a lost
connection :func:`lost` is true for it: its owner lets go of it and opens a new
one when it is next needed. Xlib never empties the buffer of a lost one and
crashes when it is full, so nothing may keep calling on it either.

The first two handlers belong to the whole process. Nothing else in it sets
them (Pillow captures over XCB and AT-SPI talks D-Bus, and neither exits), and
each open sets them again. Before libX11 1.7 there is no exit handler to set,
so a lost connection still ends the process there.
"""

from __future__ import annotations

import functools
import logging
from typing import Any, NamedTuple

log = logging.getLogger("tst_cu_mcp.x11")

#: Connections whose X server is gone, by their Display pointer.
_LOST: set[int] = set()


class _Handlers(NamedTuple):
    failed: Any
    gone: Any
    stay: Any


@functools.cache
def _handlers() -> _Handlers:
    """The C callbacks. Cached, so what Xlib holds is never collected."""
    from ctypes import CFUNCTYPE, c_int, c_void_p

    def failed(_dpy: int | None, _event: int | None) -> int:
        return 0

    def gone(dpy: int | None) -> int:
        if dpy is not None:
            _LOST.add(dpy)
        log.warning("the X server of this display is gone")
        return 0

    def stay(_dpy: int | None, _data: int | None) -> None:
        """Return, where Xlib's own exits."""

    return _Handlers(
        failed=CFUNCTYPE(c_int, c_void_p, c_void_p)(failed),
        gone=CFUNCTYPE(c_int, c_void_p)(gone),
        stay=CFUNCTYPE(None, c_void_p, c_void_p)(stay),
    )


def open_display(x11: Any, name: bytes | None = None) -> int | None:
    """Open ``name`` (else ``DISPLAY``) with ``x11``, a loaded libX11; None if it cannot."""
    from ctypes import c_char_p, c_void_p

    handlers = _handlers()
    # One connection is used from several worker threads. libX11 locks it by
    # itself from 1.8 on; before that only when asked, ahead of the open.
    x11.XInitThreads()
    for setter, handler in (
        (x11.XSetErrorHandler, handlers.failed),
        (x11.XSetIOErrorHandler, handlers.gone),
    ):
        setter.argtypes = [c_void_p]
        setter.restype = c_void_p
        setter(handler)
    x11.XOpenDisplay.argtypes = [c_char_p]
    x11.XOpenDisplay.restype = c_void_p
    dpy: int | None = x11.XOpenDisplay(name)
    if not dpy:
        return None
    # An address Xlib freed and gave out again is a new connection.
    _LOST.discard(dpy)
    if hasattr(x11, "XSetIOErrorExitHandler"):
        x11.XSetIOErrorExitHandler.argtypes = [c_void_p, c_void_p, c_void_p]
        x11.XSetIOErrorExitHandler.restype = None
        x11.XSetIOErrorExitHandler(dpy, handlers.stay, None)
    return dpy


def lost(dpy: int) -> bool:
    """Whether the X server behind this connection is gone."""
    return dpy in _LOST
