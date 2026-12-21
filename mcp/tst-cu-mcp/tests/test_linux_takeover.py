"""Telling the person's X11 input from ours (takeover's XInput2 source).

The classification is pure and runs anywhere. The class that talks to the X
server is exercised only by the opt-in desktop test at the bottom.
"""

from __future__ import annotations

import ctypes
import sys
import time
from types import SimpleNamespace
from typing import Any

import pytest

from tst_cu_mcp import safety
from tst_cu_mcp.backends.linux_takeover import (
    RAW_EVENTS,
    RAW_KEY_EVENTS,
    XI_HIERARCHY_CHANGED,
    XI_KEY_REPEAT,
    XI_RAW_BUTTON_PRESS,
    XI_RAW_BUTTON_RELEASE,
    XI_RAW_KEY_PRESS,
    XI_RAW_KEY_RELEASE,
    XI_RAW_MOTION,
    XI_SLAVE_KEYBOARD,
    XI_SLAVE_POINTER,
    Classifier,
    Device,
    event_mask,
    keycodes_down,
    present_values,
    raw_events,
    synthetic_ids,
)
from tst_cu_mcp.backends.linux_xinput import X11RawInput
from tst_cu_mcp.config import Config
from tst_cu_mcp.takeover import RealInput, TakeoverGuard

MASTER_POINTER = 1
MASTER_KEYBOARD = 2
ESC = 9

DEVICES = [
    Device(2, MASTER_POINTER, b"Virtual core pointer"),
    Device(3, MASTER_KEYBOARD, b"Virtual core keyboard"),
    Device(4, XI_SLAVE_POINTER, b"Virtual core XTEST pointer"),
    Device(5, XI_SLAVE_KEYBOARD, b"Virtual core XTEST keyboard"),
    Device(8, XI_SLAVE_POINTER, b"Logitech USB Receiver"),
    Device(10, XI_SLAVE_POINTER, b"USB Optical Mouse pointer"),
    Device(9, XI_SLAVE_KEYBOARD, b"AT Translated Set 2 keyboard"),
    Device(
        11, XI_SLAVE_POINTER, b"QEMU USB Tablet", absolute={0: (0.0, 65535.0), 1: (0.0, 32767.0)}
    ),
]


@pytest.fixture
def classifier() -> Classifier:
    return Classifier(DEVICES, escape_keycode=ESC, screen=(1000, 500))


class TestDevices:
    def test_xtest_slaves_are_ours(self) -> None:
        assert synthetic_ids(DEVICES) == {4, 5}

    def test_the_name_alone_is_not_enough(self) -> None:
        wrong_use = Device(6, XI_SLAVE_KEYBOARD, b"Virtual core XTEST pointer")
        assert synthetic_ids([wrong_use]) == frozenset()

    def test_a_second_master_has_its_own_xtest_devices(self) -> None:
        second = Device(14, XI_SLAVE_KEYBOARD, b"seat1 XTEST keyboard")
        assert synthetic_ids([second]) == {14}


class TestWireHelpers:
    def test_raw_event_mask(self) -> None:
        # Raw events are 13..17: bits 5-7 of byte 1 and 0-1 of byte 2.
        assert event_mask(RAW_EVENTS) == bytes([0x00, 0xE0, 0x03, 0x00])
        assert event_mask((XI_HIERARCHY_CHANGED,)) == bytes([0x00, 0x08, 0x00, 0x00])
        assert event_mask(()) == bytes(4)

    def test_keys_alone_when_no_agent_drives(self) -> None:
        assert raw_events("all") == RAW_EVENTS
        assert raw_events("keys") == RAW_KEY_EVENTS == (XI_RAW_KEY_PRESS, XI_RAW_KEY_RELEASE)
        assert raw_events("off") == ()
        # Raw key press and release are 13 and 14: bits 5-6 of byte 1.
        assert event_mask(raw_events("keys")) == bytes([0x00, 0x60, 0x00, 0x00])

    def test_valuators_are_sparse(self) -> None:
        # On a y-only update the first value is y.
        assert present_values(b"\x02", [-1.5]) == {1: -1.5}
        assert present_values(b"\x03", [2.0, -3.0]) == {0: 2.0, 1: -3.0}
        assert present_values(b"\x08", [1.0]) == {3: 1.0}
        assert present_values(b"\x00\x01", [7.0]) == {8: 7.0}

    def test_keymap_bitmap(self) -> None:
        keymap = bytearray(32)
        keymap[1] = 0b0000_0010  # keycode 9
        keymap[6] = 0b0100_0000  # keycode 54
        assert keycodes_down(bytes(keymap)) == {9, 54}


class TestClassifier:
    def test_our_keys_are_synthetic(self, classifier: Classifier) -> None:
        event = classifier.convert(XI_RAW_KEY_PRESS, 5, ESC, 0, {})
        assert event == RealInput("key", code=ESC, escape=True, synthetic=True)

    def test_the_persons_escape(self, classifier: Classifier) -> None:
        assert classifier.convert(XI_RAW_KEY_PRESS, 9, ESC, 0, {}) == RealInput(
            "key", code=ESC, escape=True
        )
        assert classifier.convert(XI_RAW_KEY_RELEASE, 9, ESC, 0, {}) == RealInput(
            "key", pressed=False, code=ESC, escape=True
        )

    def test_auto_repeat_is_flagged(self, classifier: Classifier) -> None:
        event = classifier.convert(XI_RAW_KEY_PRESS, 9, 38, XI_KEY_REPEAT, {})
        assert event is not None and event.repeat is True

    def test_buttons(self, classifier: Classifier) -> None:
        assert classifier.convert(XI_RAW_BUTTON_PRESS, 8, 1, 0, {}) == RealInput("button", code=1)
        assert classifier.convert(XI_RAW_BUTTON_RELEASE, 8, 3, 0, {}) == RealInput(
            "button", pressed=False, code=3
        )
        assert classifier.convert(XI_RAW_BUTTON_PRESS, 4, 1, 0, {}) == RealInput(
            "button", code=1, synthetic=True
        )

    def test_wheel_buttons(self, classifier: Classifier) -> None:
        for detail in (4, 5, 6, 7):
            assert classifier.convert(XI_RAW_BUTTON_PRESS, 8, detail, 0, {}) == RealInput("wheel")
            assert classifier.convert(XI_RAW_BUTTON_RELEASE, 8, detail, 0, {}) is None

    def test_relative_motion(self, classifier: Classifier) -> None:
        assert classifier.convert(XI_RAW_MOTION, 8, 0, 0, {0: 3.0, 1: -4.0}) == RealInput(
            "motion", dx=3.0, dy=-4.0
        )
        assert classifier.convert(XI_RAW_MOTION, 8, 0, 0, {1: 2.0}) == RealInput("motion", dy=2.0)

    def test_our_motion_is_synthetic(self, classifier: Classifier) -> None:
        event = classifier.convert(XI_RAW_MOTION, 4, 0, 0, {0: 900.0})
        assert event == RealInput("motion", synthetic=True)

    def test_smooth_scroll_valuators_are_a_wheel(self, classifier: Classifier) -> None:
        assert classifier.convert(XI_RAW_MOTION, 8, 0, 0, {3: 1.0}) == RealInput("wheel")
        assert classifier.convert(XI_RAW_MOTION, 8, 0, 0, {3: 0.0}) is None

    def test_absolute_devices_move_by_the_change(self, classifier: Classifier) -> None:
        # The first report is where it is, not a move.
        assert classifier.convert(XI_RAW_MOTION, 11, 0, 0, {0: 30000.0, 1: 100.0}) is None
        event = classifier.convert(XI_RAW_MOTION, 11, 0, 0, {0: 30655.35, 1: 100.0})
        assert event is not None
        assert event.dx == pytest.approx(10.0)
        assert event.dy == 0.0

    def test_a_new_device_list_restarts_positions(self, classifier: Classifier) -> None:
        classifier.convert(XI_RAW_MOTION, 11, 0, 0, {0: 0.0})
        classifier.update(DEVICES)
        assert classifier.convert(XI_RAW_MOTION, 11, 0, 0, {0: 60000.0}) is None

    def test_no_named_source_is_ignored(self, classifier: Classifier) -> None:
        assert classifier.convert(XI_RAW_KEY_PRESS, 0, 38, 0, {}) is None
        assert classifier.convert(XI_RAW_KEY_PRESS, 1, 38, 0, {}) is None

    def test_a_device_not_listed_is_the_person(self, classifier: Classifier) -> None:
        # Plugged in after the last scan: unknown sources count as human.
        assert classifier.convert(XI_RAW_BUTTON_PRESS, 42, 1, 0, {}) == RealInput("button", code=1)


class TestWithTheGuard:
    def test_only_the_persons_event_pauses(self, classifier: Classifier) -> None:
        engaged: list[str] = []
        guard = TakeoverGuard(engage=engaged.append, switches=Config)
        guard.action_started()
        guard.start_listening(frozenset())
        ours = [
            classifier.convert(XI_RAW_MOTION, 4, 0, 0, {0: 500.0, 1: 500.0}),
            classifier.convert(XI_RAW_BUTTON_PRESS, 4, 1, 0, {}),
            classifier.convert(XI_RAW_KEY_PRESS, 5, ESC, 0, {}),
            classifier.convert(XI_RAW_KEY_PRESS, 5, ESC, 0, {}),
        ]
        for event in ours:
            assert event is not None
            assert guard.feed(event) is None
        theirs = classifier.convert(XI_RAW_MOTION, 8, 0, 0, {0: 7.0})
        assert theirs is not None
        assert guard.feed(theirs) == safety.PAUSED_REASON
        assert engaged == [safety.PAUSED_REASON]


class _XIEventMask(ctypes.Structure):
    _fields_ = (
        ("deviceid", ctypes.c_int),
        ("mask_len", ctypes.c_int),
        ("mask", ctypes.POINTER(ctypes.c_ubyte)),
    )


class FakeXlib:
    """libX11 and libXi, as far as choosing what to receive uses them."""

    def __init__(self) -> None:
        #: (raw mask on the masters, mask on all devices, queued events dropped).
        self.selects: list[tuple[bytes, bytes, bool]] = []
        self._masks: tuple[bytes, bytes] = (b"", b"")
        self.keymaps = 0

    def XISelectEvents(self, _dpy: int, _root: int, masks: Any, _count: int) -> int:
        self._masks = (bytes(masks[0].mask[:4]), bytes(masks[1].mask[:4]))
        return 0

    def XSync(self, _dpy: int, discard: int) -> None:
        self.selects.append((*self._masks, bool(discard)))

    def XQueryKeymap(self, _dpy: int, keys: Any) -> None:
        self.keymaps += 1
        keys[1] = b"\x02"  # keycode 9 is down

    def XIQueryDevice(self, _dpy: int, _which: int, _count: Any) -> None:
        return None

    def XKeysymToKeycode(self, _dpy: int, _keysym: int) -> int:
        return ESC


def _fake_source() -> tuple[X11RawInput, FakeXlib]:
    lib = FakeXlib()
    source = X11RawInput.__new__(X11RawInput)
    source._ns = SimpleNamespace(
        ctypes=ctypes,
        x11=lib,
        xi=lib,
        XIEventMask=_XIEventMask,
        POINTER=ctypes.POINTER,
        c_ubyte=ctypes.c_ubyte,
        c_int=ctypes.c_int,
    )
    source._dpy = 1
    source._root = 1
    source._selected = "off"
    source._classifier = Classifier([], escape_keycode=ESC, screen=(10, 10))
    return source, lib


class TestSelection:
    """What the X11 source asks the server for at each level (no X server)."""

    KEYS = event_mask(RAW_KEY_EVENTS)
    ALL = event_mask(RAW_EVENTS)
    HIERARCHY = event_mask((XI_HIERARCHY_CHANGED,))
    NONE = bytes(4)

    def test_a_fresh_listen_drops_the_queue_and_reads_held_keys(self) -> None:
        source, lib = _fake_source()
        assert source.listen("keys") == {ESC}
        assert lib.selects == [(self.KEYS, self.HIERARCHY, True)]

    def test_keys_to_all_and_back_keeps_the_queue(self) -> None:
        source, lib = _fake_source()
        source.listen("keys")
        assert source.listen("all") == frozenset()
        assert source.listen("keys") == frozenset()
        assert lib.selects[1:] == [
            (self.ALL, self.HIERARCHY, False),
            (self.KEYS, self.HIERARCHY, False),
        ]
        assert lib.keymaps == 1

    def test_off_selects_nothing_and_the_next_listen_is_fresh(self) -> None:
        source, lib = _fake_source()
        source.listen("all")
        source.listen("off")
        assert lib.selects[-1] == (self.NONE, self.NONE, True)
        assert source.listen("all") == {ESC}
        assert lib.selects[-1] == (self.ALL, self.HIERARCHY, True)
        assert lib.keymaps == 2


def _x11_session() -> bool:
    from tst_cu_mcp.backends.linux import linux_session_kind

    return sys.platform.startswith("linux") and linux_session_kind() == "x11"


@pytest.mark.desktop
@pytest.mark.skipif(not _x11_session(), reason="a native X11 session is required")
class TestLiveX11:
    """Our own XTEST input, read back from the X server, is never the person's.

    Moves the pointer 40 px and back. Run with ``pytest -m desktop`` on X11
    (Xvfb works), without touching the mouse or keyboard meanwhile.
    """

    def test_our_input_reads_back_as_ours(self) -> None:
        from tst_cu_mcp.backends import linux_x11
        from tst_cu_mcp.backends.linux_keys import XK_SHIFT_L
        from tst_cu_mcp.backends.linux_xinput import X11RawInput

        source = X11RawInput()
        try:
            source.listen("all")
            x, y = linux_x11.cursor_position()
            linux_x11.move_mouse(x + 40, y)
            linux_x11.press_keysym(XK_SHIFT_L, down=True)
            linux_x11.press_keysym(XK_SHIFT_L, down=False)
            linux_x11.move_mouse(x, y)
            seen: list[RealInput] = []
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and len(seen) < 4:
                seen.extend(source.read())
                time.sleep(0.05)
            assert seen, "no raw events came back from the X server"
            assert all(event.synthetic for event in seen), seen
        finally:
            source.listen("off")
            source.close()
