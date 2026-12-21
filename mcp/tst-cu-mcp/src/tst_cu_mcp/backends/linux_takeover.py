"""The person's own mouse and keyboard on X11, told apart from ours (takeover).

XInput2 raw events on the root window (read by
:mod:`tst_cu_mcp.backends.linux_xinput`) are classified here. Since XI 2.1 each raw
event names the slave device it came from (``sourceid``). Everything this
server clicks or types goes through XTEST, whose slave devices are named
"... XTEST pointer" / "... XTEST keyboard"; every other device is the
person. Classifying by device, not by timing, is what keeps our own input
from counting even when the server delivers it after our call returned.
The approach follows DeskDive (``src/desktop/x11/events.rs``).

This module is pure: no X connection, so it is tested anywhere.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from tst_cu_mcp.takeover import Listening, RealInput

XI_HIERARCHY_CHANGED = 11
XI_RAW_KEY_PRESS = 13
XI_RAW_KEY_RELEASE = 14
XI_RAW_BUTTON_PRESS = 15
XI_RAW_BUTTON_RELEASE = 16
XI_RAW_MOTION = 17
RAW_KEY_EVENTS = (XI_RAW_KEY_PRESS, XI_RAW_KEY_RELEASE)
RAW_EVENTS = (
    *RAW_KEY_EVENTS,
    XI_RAW_BUTTON_PRESS,
    XI_RAW_BUTTON_RELEASE,
    XI_RAW_MOTION,
)
XI_ALL_DEVICES = 0
XI_ALL_MASTER_DEVICES = 1
XI_SLAVE_POINTER = 3
XI_SLAVE_KEYBOARD = 4
XI_VALUATOR_CLASS = 2
XI_MODE_ABSOLUTE = 1
XI_KEY_REPEAT = 1 << 16
GENERIC_EVENT = 35
MAPPING_NOTIFY = 34
XK_ESCAPE = 0xFF1B
WHEEL_BUTTONS = frozenset({4, 5, 6, 7})
MASK_BYTES = 4

#: (min, max) of an absolute valuator.
AxisRange = tuple[float, float]


@dataclass(frozen=True)
class Device:
    """One XI device, as far as classification needs it."""

    deviceid: int
    use: int
    name: bytes
    #: Valuator number (0 = x, 1 = y) -> range, for axes that report positions.
    absolute: Mapping[int, AxisRange] = field(default_factory=dict)


def synthetic_ids(devices: Iterable[Device]) -> frozenset[int]:
    """The XTEST slave devices: input made by this server or another injector."""
    return frozenset(
        d.deviceid
        for d in devices
        if (d.use == XI_SLAVE_POINTER and d.name.endswith(b" XTEST pointer"))
        or (d.use == XI_SLAVE_KEYBOARD and d.name.endswith(b" XTEST keyboard"))
    )


def raw_events(what: Listening) -> tuple[int, ...]:
    """The raw events to select: keys alone keep an idle session's traffic low."""
    if what == "all":
        return RAW_EVENTS
    if what == "keys":
        return RAW_KEY_EVENTS
    return ()


def event_mask(events: Iterable[int]) -> bytes:
    """An XI event mask with one bit per event type."""
    mask = bytearray(MASK_BYTES)
    for event in events:
        mask[event >> 3] |= 1 << (event & 7)
    return bytes(mask)


def present_values(mask: bytes, values: Sequence[float]) -> dict[int, float]:
    """Valuator number -> value. XI sends only the set bits' values, in order."""
    numbers = [i * 8 + bit for i, byte in enumerate(mask) for bit in range(8) if byte & (1 << bit)]
    return dict(zip(numbers, values, strict=False))


def keycodes_down(keymap: bytes) -> frozenset[int]:
    """Keycodes set in an ``XQueryKeymap`` bitmap."""
    return frozenset(
        i * 8 + bit for i, byte in enumerate(keymap) for bit in range(8) if byte & (1 << bit)
    )


class Classifier:
    """Raw XI events -> :class:`RealInput`. Pure, so it is tested without X."""

    def __init__(
        self,
        devices: Iterable[Device],
        *,
        escape_keycode: int,
        screen: tuple[int, int],
    ) -> None:
        self.escape_keycode = escape_keycode
        self.screen = screen
        self.synthetic: frozenset[int] = frozenset()
        self._absolute: dict[int, Mapping[int, AxisRange]] = {}
        self._last: dict[tuple[int, int], float] = {}
        self.update(devices)

    def update(self, devices: Iterable[Device]) -> None:
        """New device list (hierarchy change or a fresh listen); positions restart."""
        listed = list(devices)
        self.synthetic = synthetic_ids(listed)
        self._absolute = {d.deviceid: d.absolute for d in listed if d.absolute}
        self._last = {}

    def convert(
        self,
        evtype: int,
        sourceid: int,
        detail: int,
        flags: int,
        values: Mapping[int, float],
    ) -> RealInput | None:
        # Ids 0 and 1 mean "all devices" / "all masters": no real source named.
        if sourceid < 2:
            return None
        synthetic = sourceid in self.synthetic
        if evtype in (XI_RAW_KEY_PRESS, XI_RAW_KEY_RELEASE):
            return RealInput(
                "key",
                pressed=evtype == XI_RAW_KEY_PRESS,
                code=detail,
                escape=detail == self.escape_keycode,
                repeat=bool(flags & XI_KEY_REPEAT),
                synthetic=synthetic,
            )
        if evtype in (XI_RAW_BUTTON_PRESS, XI_RAW_BUTTON_RELEASE):
            pressed = evtype == XI_RAW_BUTTON_PRESS
            if detail in WHEEL_BUTTONS:
                return RealInput("wheel", synthetic=synthetic) if pressed else None
            return RealInput("button", pressed=pressed, code=detail, synthetic=synthetic)
        if evtype != XI_RAW_MOTION:
            return None
        if synthetic:
            return RealInput("motion", synthetic=True)
        dx = self._moved_by(sourceid, 0, values)
        dy = self._moved_by(sourceid, 1, values)
        if dx or dy:
            return RealInput("motion", dx=dx, dy=dy)
        # Smooth-scroll and other valuators: a wheel turn, a pen press.
        if any(value for number, value in values.items() if number > 1):
            return RealInput("wheel")
        return None

    def _moved_by(self, sourceid: int, axis: int, values: Mapping[int, float]) -> float:
        value = values.get(axis)
        if value is None:
            return 0.0
        span = self._absolute.get(sourceid, {}).get(axis)
        if span is None:
            return value
        # An absolute device (a tablet, a VM pointer) reports where it is:
        # the move is the change, scaled from device units to the screen.
        last = self._last.get((sourceid, axis))
        self._last[(sourceid, axis)] = value
        if last is None:
            return 0.0
        low, high = span
        if high <= low:
            return value - last
        return (value - last) * self.screen[axis] / (high - low)


__all__ = [
    "Classifier",
    "Device",
    "event_mask",
    "keycodes_down",
    "present_values",
    "raw_events",
    "synthetic_ids",
]
