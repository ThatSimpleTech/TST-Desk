"""XInput2 over ctypes: the takeover source for an X11 session.

A Display connection of its own, used only by the takeover thread, with raw
events selected on the root window: key, button and motion while an agent
drives, key events alone otherwise (double Escape), none when neither is on.
Events are classified by
:class:`~tst_cu_mcp.backends.linux_takeover.Classifier`.

Nothing here touches X at import time, so the module imports anywhere.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from tst_cu_mcp.backends import linux_xlib
from tst_cu_mcp.backends.linux_takeover import (
    GENERIC_EVENT,
    MAPPING_NOTIFY,
    MASK_BYTES,
    RAW_EVENTS,
    XI_ALL_DEVICES,
    XI_ALL_MASTER_DEVICES,
    XI_HIERARCHY_CHANGED,
    XI_MODE_ABSOLUTE,
    XI_RAW_MOTION,
    XI_VALUATOR_CLASS,
    XK_ESCAPE,
    AxisRange,
    Classifier,
    Device,
    event_mask,
    keycodes_down,
    present_values,
    raw_events,
)
from tst_cu_mcp.takeover import DisplayGone, Listening, RealInput, TakeoverUnavailable


def _bind() -> SimpleNamespace:
    """Load libX11 and libXi with the prototypes this module needs."""
    import ctypes
    from ctypes import (
        POINTER,
        Structure,
        Union,
        c_char,
        c_char_p,
        c_double,
        c_int,
        c_long,
        c_ubyte,
        c_uint,
        c_ulong,
        c_void_p,
    )

    class XGenericEventCookie(Structure):
        _fields_ = (
            ("type", c_int),
            ("serial", c_ulong),
            ("send_event", c_int),
            ("display", c_void_p),
            ("extension", c_int),
            ("evtype", c_int),
            ("cookie", c_uint),
            ("data", c_void_p),
        )

    class XEvent(Union):
        _fields_ = (("type", c_int), ("xcookie", XGenericEventCookie), ("pad", c_long * 24))

    class XIValuatorState(Structure):
        _fields_ = (("mask_len", c_int), ("mask", POINTER(c_ubyte)), ("values", POINTER(c_double)))

    class XIRawEvent(Structure):
        _fields_ = (
            ("type", c_int),
            ("serial", c_ulong),
            ("send_event", c_int),
            ("display", c_void_p),
            ("extension", c_int),
            ("evtype", c_int),
            ("time", c_ulong),
            ("deviceid", c_int),
            ("sourceid", c_int),
            ("detail", c_int),
            ("flags", c_int),
            ("valuators", XIValuatorState),
            ("raw_values", POINTER(c_double)),
        )

    class XIEventMask(Structure):
        _fields_ = (("deviceid", c_int), ("mask_len", c_int), ("mask", POINTER(c_ubyte)))

    class XIAnyClassInfo(Structure):
        _fields_ = (("type", c_int), ("sourceid", c_int))

    class XIValuatorClassInfo(Structure):
        _fields_ = (
            ("type", c_int),
            ("sourceid", c_int),
            ("number", c_int),
            ("label", c_ulong),
            ("min", c_double),
            ("max", c_double),
            ("value", c_double),
            ("resolution", c_int),
            ("mode", c_int),
        )

    class XIDeviceInfo(Structure):
        _fields_ = (
            ("deviceid", c_int),
            ("name", c_char_p),
            ("use", c_int),
            ("attachment", c_int),
            ("enabled", c_int),
            ("num_classes", c_int),
            ("classes", POINTER(POINTER(XIAnyClassInfo))),
        )

    try:
        x11 = ctypes.CDLL("libX11.so.6")
        xi = ctypes.CDLL("libXi.so.6")
    except OSError as exc:
        raise TakeoverUnavailable(f"libXi is not installed ({exc})") from exc

    int_p = POINTER(c_int)
    x11.XCloseDisplay.argtypes = [c_void_p]
    x11.XDefaultRootWindow.argtypes = [c_void_p]
    x11.XDefaultRootWindow.restype = c_ulong
    x11.XDefaultScreen.argtypes = [c_void_p]
    x11.XDefaultScreen.restype = c_int
    x11.XDisplayWidth.argtypes = [c_void_p, c_int]
    x11.XDisplayWidth.restype = c_int
    x11.XDisplayHeight.argtypes = [c_void_p, c_int]
    x11.XDisplayHeight.restype = c_int
    x11.XQueryExtension.argtypes = [c_void_p, c_char_p, int_p, int_p, int_p]
    x11.XQueryExtension.restype = c_int
    x11.XConnectionNumber.argtypes = [c_void_p]
    x11.XConnectionNumber.restype = c_int
    x11.XPending.argtypes = [c_void_p]
    x11.XPending.restype = c_int
    x11.XNextEvent.argtypes = [c_void_p, POINTER(XEvent)]
    x11.XGetEventData.argtypes = [c_void_p, POINTER(XGenericEventCookie)]
    x11.XGetEventData.restype = c_int
    x11.XFreeEventData.argtypes = [c_void_p, POINTER(XGenericEventCookie)]
    x11.XFreeEventData.restype = None
    x11.XSync.argtypes = [c_void_p, c_int]
    x11.XQueryKeymap.argtypes = [c_void_p, POINTER(c_char)]
    x11.XKeysymToKeycode.argtypes = [c_void_p, c_ulong]
    x11.XKeysymToKeycode.restype = c_ubyte
    x11.XRefreshKeyboardMapping.argtypes = [POINTER(XEvent)]

    xi.XIQueryVersion.argtypes = [c_void_p, int_p, int_p]
    xi.XIQueryVersion.restype = c_int
    xi.XISelectEvents.argtypes = [c_void_p, c_ulong, POINTER(XIEventMask), c_int]
    xi.XISelectEvents.restype = c_int
    xi.XIQueryDevice.argtypes = [c_void_p, c_int, int_p]
    xi.XIQueryDevice.restype = POINTER(XIDeviceInfo)
    xi.XIFreeDeviceInfo.argtypes = [POINTER(XIDeviceInfo)]
    xi.XIFreeDeviceInfo.restype = None

    return SimpleNamespace(
        ctypes=ctypes,
        x11=x11,
        xi=xi,
        XEvent=XEvent,
        XIRawEvent=XIRawEvent,
        XIEventMask=XIEventMask,
        XIValuatorClassInfo=XIValuatorClassInfo,
        POINTER=POINTER,
        c_int=c_int,
        c_ubyte=c_ubyte,
    )


class X11RawInput:
    """The takeover source for an X11 session. Opened on the takeover thread."""

    def __init__(self) -> None:
        ns = _bind()
        self._ns = ns
        self._dpy: Any = linux_xlib.open_display(ns.x11)
        if not self._dpy:
            raise DisplayGone("cannot open the X display")
        try:
            self._opcode = self._xi_opcode()
            self._root = int(ns.x11.XDefaultRootWindow(self._dpy))
            screen = int(ns.x11.XDefaultScreen(self._dpy))
            size = (
                int(ns.x11.XDisplayWidth(self._dpy, screen)),
                int(ns.x11.XDisplayHeight(self._dpy, screen)),
            )
            self._classifier = Classifier(
                self._devices(), escape_keycode=self._escape_keycode(), screen=size
            )
            self._selected: Listening = "off"
        except BaseException:
            ns.x11.XCloseDisplay(self._dpy)
            raise

    def _xi_opcode(self) -> int:
        ns = self._ns
        opcode, first_event, first_error = ns.c_int(), ns.c_int(), ns.c_int()
        if not ns.x11.XQueryExtension(
            self._dpy,
            b"XInputExtension",
            ns.ctypes.byref(opcode),
            ns.ctypes.byref(first_event),
            ns.ctypes.byref(first_error),
        ):
            raise TakeoverUnavailable("the X server has no XInput extension")
        major, minor = ns.c_int(2), ns.c_int(2)
        status = ns.xi.XIQueryVersion(self._dpy, ns.ctypes.byref(major), ns.ctypes.byref(minor))
        # Raw events name their source device from XI 2.1 on.
        if status != 0 or (major.value, minor.value) < (2, 1):
            raise TakeoverUnavailable("the X server's XInput is older than 2.1")
        return int(opcode.value)

    def _escape_keycode(self) -> int:
        return int(self._ns.x11.XKeysymToKeycode(self._dpy, XK_ESCAPE))

    def _devices(self) -> list[Device]:
        ns = self._ns
        count = ns.c_int()
        infos = ns.xi.XIQueryDevice(self._dpy, XI_ALL_DEVICES, ns.ctypes.byref(count))
        if not infos:
            return []
        try:
            return [self._device(infos[i]) for i in range(int(count.value))]
        finally:
            ns.xi.XIFreeDeviceInfo(infos)

    def _device(self, info: Any) -> Device:
        ns = self._ns
        absolute: dict[int, AxisRange] = {}
        for c in range(int(info.num_classes)):
            entry = info.classes[c]
            if not entry or entry.contents.type != XI_VALUATOR_CLASS:
                continue
            valuator = ns.ctypes.cast(entry, ns.POINTER(ns.XIValuatorClassInfo)).contents
            if valuator.number in (0, 1) and valuator.mode == XI_MODE_ABSOLUTE:
                absolute[int(valuator.number)] = (float(valuator.min), float(valuator.max))
        return Device(
            deviceid=int(info.deviceid),
            use=int(info.use),
            name=bytes(info.name or b""),
            absolute=absolute,
        )

    def _select(self, what: Listening, *, drop_queued: bool) -> None:
        ns = self._ns
        masks = (ns.XIEventMask * 2)()
        raw = (ns.c_ubyte * MASK_BYTES).from_buffer_copy(event_mask(raw_events(what)))
        hierarchy = (ns.c_ubyte * MASK_BYTES).from_buffer_copy(
            event_mask((XI_HIERARCHY_CHANGED,) if what != "off" else ())
        )
        for slot, (device, bits) in enumerate(
            ((XI_ALL_MASTER_DEVICES, raw), (XI_ALL_DEVICES, hierarchy))
        ):
            masks[slot].deviceid = device
            masks[slot].mask_len = MASK_BYTES
            masks[slot].mask = ns.ctypes.cast(bits, ns.POINTER(ns.c_ubyte))
        ns.xi.XISelectEvents(self._dpy, self._root, masks, 2)
        # Applied now. Going from keys to all input or back keeps what is
        # queued, so a key pressed at that moment still counts.
        ns.x11.XSync(self._dpy, 1 if drop_queued else 0)
        self._check_display()

    def _check_display(self) -> None:
        if linux_xlib.lost(self._dpy):
            raise DisplayGone("the X display went away")

    def fileno(self) -> int:
        return int(self._ns.x11.XConnectionNumber(self._dpy))

    def listen(self, what: Listening) -> frozenset[int]:
        fresh = self._selected == "off"
        self._select(what, drop_queued=fresh or what == "off")
        self._selected = what
        if what == "off" or not fresh:
            return frozenset()
        self._classifier.update(self._devices())
        self._classifier.escape_keycode = self._escape_keycode()
        keys = self._ns.ctypes.create_string_buffer(32)
        self._ns.x11.XQueryKeymap(self._dpy, keys)
        return keycodes_down(keys.raw)

    def read(self) -> list[RealInput]:
        ns = self._ns
        found: list[RealInput] = []
        event = ns.XEvent()
        while ns.x11.XPending(self._dpy) > 0:
            ns.x11.XNextEvent(self._dpy, ns.ctypes.byref(event))
            if event.type == MAPPING_NOTIFY:
                ns.x11.XRefreshKeyboardMapping(ns.ctypes.byref(event))
                self._classifier.escape_keycode = self._escape_keycode()
                continue
            cookie = event.xcookie
            if event.type != GENERIC_EVENT or cookie.extension != self._opcode:
                continue
            if not ns.x11.XGetEventData(self._dpy, ns.ctypes.byref(cookie)):
                continue
            try:
                converted = self._convert(cookie.evtype, cookie.data)
            finally:
                ns.x11.XFreeEventData(self._dpy, ns.ctypes.byref(cookie))
            if converted is not None:
                found.append(converted)
        # Its socket reads as ready for ever once the server is gone.
        self._check_display()
        return found

    def _convert(self, evtype: int, data: int | None) -> RealInput | None:
        ns = self._ns
        if evtype == XI_HIERARCHY_CHANGED:
            self._classifier.update(self._devices())
            return None
        if evtype not in RAW_EVENTS or not data:
            return None
        raw = ns.ctypes.cast(data, ns.POINTER(ns.XIRawEvent)).contents
        values: dict[int, float] = {}
        if evtype == XI_RAW_MOTION and raw.valuators.mask_len > 0:
            mask = bytes(raw.valuators.mask[: raw.valuators.mask_len])
            count = sum(bin(byte).count("1") for byte in mask)
            values = present_values(mask, raw.valuators.values[:count])
        return self._classifier.convert(
            int(evtype), int(raw.sourceid), int(raw.detail), int(raw.flags), values
        )

    def close(self) -> None:
        if self._dpy and not linux_xlib.lost(self._dpy):
            self._ns.x11.XCloseDisplay(self._dpy)
        self._dpy = None


__all__ = ["X11RawInput"]
