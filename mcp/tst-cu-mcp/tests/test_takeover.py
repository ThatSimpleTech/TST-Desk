"""Physical takeover and double Escape (the DeskDive port).

The rules run against a fake clock and hand-made events, the watcher thread
against a fake input source, and the abort path through the real policy
layer and Linux backend with only the XTEST call replaced. No display.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tst_cu_mcp import input_control, safety, server, takeover
from tst_cu_mcp.backends import linux_x11
from tst_cu_mcp.backends.linux_keys import XK_CONTROL_L, XK_SHIFT_L
from tst_cu_mcp.config import Config, load_config, save_config
from tst_cu_mcp.takeover import Listening, RealInput, TakeoverGuard, TakeoverUnavailable
from tst_cu_mcp.takeover_watch import Watcher
from tst_cu_mcp.tools.health import health_report

#: Taken before conftest swaps it out, for the tests that need the real choice.
REAL_SOURCE_FACTORY = takeover._source_factory

PAUSED = (
    "Paused by the person: they used the mouse or keyboard. Nothing was done. "
    "It resumes when they press Resume in TST Desk."
)
STOPPED = (
    "Stopped by the person (Escape twice). End the desktop task and tell them what you were doing."
)
ESC = 9


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Switches:
    def __init__(self) -> None:
        self.config = Config()

    def __call__(self) -> Config:
        return self.config

    def set(self, *, enabled: bool = True, double_escape: bool = True) -> None:
        self.config = Config(takeover_enabled=enabled, takeover_double_escape=double_escape)


class Rig:
    """A guard with a fake clock, switches and stop-file."""

    def __init__(self) -> None:
        self.clock = Clock()
        self.switches = Switches()
        self.engaged: list[str] = []
        self.guard = TakeoverGuard(
            engage=self.engaged.append, switches=self.switches, clock=self.clock
        )

    def arm(self, *, held: frozenset[int] = frozenset()) -> None:
        """One action just ended; the watcher has started listening."""
        self.guard.action_started()
        self.guard.action_ended()
        self.guard.start_listening(held)

    def key(self, code: int, *, pressed: bool = True, **extra: bool) -> str | None:
        return self.guard.feed(RealInput("key", pressed=pressed, code=code, **extra))

    def escape(self) -> str | None:
        reason = self.guard.feed(RealInput("key", code=ESC, escape=True))
        self.guard.feed(RealInput("key", pressed=False, code=ESC, escape=True))
        return reason


@pytest.fixture
def rig() -> Rig:
    return Rig()


@pytest.fixture
def stop_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Never the real ~/.tst-cu-mcp/STOP."""
    path = tmp_path / "STOP"
    monkeypatch.setenv(safety.STOP_FILE_ENV, str(path))
    monkeypatch.delenv(safety.STOP_ENV, raising=False)
    safety.set_config(None)
    yield path
    safety.set_config(None)


class TestPointer:
    def test_motion_inside_the_deadband_is_a_bump(self, rig: Rig) -> None:
        rig.arm()
        assert rig.guard.feed(RealInput("motion", dx=3)) is None
        assert rig.guard.feed(RealInput("motion", dy=3)) is None
        assert rig.engaged == []

    def test_motion_past_the_deadband_pauses(self, rig: Rig) -> None:
        rig.arm()
        assert rig.guard.feed(RealInput("motion", dx=4)) is None
        assert rig.guard.feed(RealInput("motion", dx=3)) == safety.PAUSED_REASON
        assert rig.engaged == [safety.PAUSED_REASON]

    def test_exactly_the_deadband_is_still_a_bump(self, rig: Rig) -> None:
        rig.arm()
        assert rig.guard.feed(RealInput("motion", dx=6)) is None

    def test_jitter_back_and_forth_cancels(self, rig: Rig) -> None:
        rig.arm()
        for _ in range(10):
            assert rig.guard.feed(RealInput("motion", dx=5)) is None
            assert rig.guard.feed(RealInput("motion", dx=-5)) is None
        assert rig.engaged == []

    def test_button_press_pauses(self, rig: Rig) -> None:
        rig.arm()
        assert rig.guard.feed(RealInput("button", code=1)) == safety.PAUSED_REASON

    def test_button_release_alone_does_not(self, rig: Rig) -> None:
        # A button held before arming is let go: not a new press.
        rig.arm()
        assert rig.guard.feed(RealInput("button", pressed=False, code=1)) is None

    def test_wheel_pauses(self, rig: Rig) -> None:
        rig.arm()
        assert rig.guard.feed(RealInput("wheel")) == safety.PAUSED_REASON


class TestKeys:
    def test_a_key_press_pauses(self, rig: Rig) -> None:
        rig.arm()
        assert rig.key(38) == safety.PAUSED_REASON

    def test_a_key_held_before_arming_is_not_a_press(self, rig: Rig) -> None:
        rig.arm(held=frozenset({38}))
        assert rig.key(38) is None
        assert rig.key(38, pressed=False) is None
        assert rig.engaged == []
        # Let go and pressed again: that is a new press.
        assert rig.key(38) == safety.PAUSED_REASON

    def test_auto_repeat_is_not_a_press(self, rig: Rig) -> None:
        rig.arm()
        assert rig.key(38, repeat=True) is None

    def test_our_release_clears_a_key_we_held_when_listening_began(self, rig: Rig) -> None:
        rig.arm(held=frozenset({50}))
        assert rig.key(50, pressed=False, synthetic=True) is None
        assert rig.key(50) == safety.PAUSED_REASON


class TestOwnInput:
    def test_our_own_input_never_counts(self, rig: Rig) -> None:
        rig.arm()
        own = [
            RealInput("motion", dx=500, dy=500, synthetic=True),
            RealInput("button", code=1, synthetic=True),
            RealInput("wheel", synthetic=True),
            RealInput("key", code=38, synthetic=True),
            RealInput("key", code=ESC, escape=True, synthetic=True),
            RealInput("key", code=ESC, escape=True, synthetic=True),
        ]
        for event in own:
            assert rig.guard.feed(event) is None
        assert rig.engaged == []

    def test_our_move_delivered_after_the_action_returned_is_ignored(self, rig: Rig) -> None:
        rig.arm()
        rig.clock.now += 0.2
        assert rig.guard.feed(RealInput("motion", dx=300, synthetic=True)) is None
        assert rig.engaged == []


class TestArming:
    def test_no_pause_before_any_action(self, rig: Rig) -> None:
        rig.guard.start_listening(frozenset())
        assert rig.guard.armed() is False
        assert rig.key(38) is None
        assert rig.guard.listening() == "keys"

    def test_an_action_in_flight_is_armed_however_long_it_runs(self, rig: Rig) -> None:
        rig.guard.action_started()
        rig.clock.now += 600
        assert rig.guard.armed() is True

    def test_armed_until_the_linger_after_the_last_action(self, rig: Rig) -> None:
        rig.arm()
        rig.clock.now += 29.9
        assert rig.guard.armed() is True
        rig.clock.now += 0.1
        assert rig.guard.armed() is False
        assert rig.guard.listening() == "keys"
        assert rig.key(38) is None
        assert rig.guard.feed(RealInput("button", code=1)) is None
        assert rig.engaged == []

    def test_a_takeover_disarms_until_the_next_action(self, rig: Rig) -> None:
        rig.arm()
        assert rig.key(38) == safety.PAUSED_REASON
        assert rig.guard.armed() is False
        assert rig.key(39) is None
        assert rig.engaged == [safety.PAUSED_REASON]
        rig.guard.action_started()
        assert rig.guard.armed() is True

    def test_a_takeover_mid_action_does_not_rearm_when_it_ends(self, rig: Rig) -> None:
        rig.guard.action_started()
        rig.guard.start_listening(frozenset())
        assert rig.key(38) == safety.PAUSED_REASON
        assert rig.guard.feed(RealInput("button", code=1)) is None
        rig.guard.action_ended()
        assert rig.guard.armed() is False
        assert rig.key(39) is None
        assert rig.engaged == [safety.PAUSED_REASON]

    def test_both_switches_off_means_nothing_to_listen_for(self, rig: Rig) -> None:
        rig.switches.set(enabled=False, double_escape=False)
        rig.arm()
        assert rig.guard.listening() == "off"

    @pytest.mark.parametrize(
        ("enabled", "double_escape", "armed", "expected"),
        [
            (True, True, True, "all"),
            (True, True, False, "keys"),
            (True, False, True, "all"),
            (True, False, False, "off"),
            (False, True, True, "keys"),
            (False, True, False, "keys"),
            (False, False, True, "off"),
        ],
    )
    def test_what_the_watcher_receives(
        self, rig: Rig, enabled: bool, double_escape: bool, armed: bool, expected: str
    ) -> None:
        rig.switches.set(enabled=enabled, double_escape=double_escape)
        if armed:
            rig.arm()
        assert rig.guard.listening() == expected


class TestDoubleEscape:
    def test_twice_within_the_window_stops(self, rig: Rig) -> None:
        rig.arm()
        assert rig.escape() == safety.PAUSED_REASON
        rig.clock.now += 0.3
        assert rig.escape() == safety.STOPPED_REASON
        assert rig.engaged == [safety.PAUSED_REASON, safety.STOPPED_REASON]

    def test_twice_outside_the_window_only_pauses(self, rig: Rig) -> None:
        rig.arm()
        assert rig.escape() == safety.PAUSED_REASON
        rig.clock.now += 0.4
        assert rig.escape() is None
        assert rig.engaged == [safety.PAUSED_REASON]

    def test_still_listening_for_the_second_escape_after_pausing(self, rig: Rig) -> None:
        rig.arm()
        rig.escape()
        rig.clock.now += 0.2
        assert rig.guard.listening() == "keys"
        rig.clock.now += 60
        assert rig.guard.listening() == "keys"

    def test_double_escape_works_with_takeover_off(self, rig: Rig) -> None:
        rig.switches.set(enabled=False)
        rig.arm()
        assert rig.guard.feed(RealInput("motion", dx=50)) is None
        assert rig.key(38) is None
        assert rig.escape() is None
        rig.clock.now += 0.1
        assert rig.escape() == safety.STOPPED_REASON
        assert rig.engaged == [safety.STOPPED_REASON]

    def test_double_escape_off_leaves_a_pause(self, rig: Rig) -> None:
        rig.switches.set(double_escape=False)
        rig.arm()
        assert rig.escape() == safety.PAUSED_REASON
        rig.clock.now += 0.1
        assert rig.escape() is None
        assert rig.engaged == [safety.PAUSED_REASON]


class TestEscapeAnyTime:
    """Double Escape counts whether or not an agent is driving."""

    def test_twice_when_never_armed_stops(self, rig: Rig) -> None:
        rig.guard.start_listening(frozenset())
        assert rig.escape() is None
        rig.clock.now += 0.3
        assert rig.escape() == safety.STOPPED_REASON
        assert rig.engaged == [safety.STOPPED_REASON]

    def test_twice_long_after_the_last_action_stops(self, rig: Rig) -> None:
        rig.arm()
        rig.clock.now += 600
        assert rig.guard.armed() is False
        assert rig.escape() is None
        rig.clock.now += 0.1
        assert rig.escape() == safety.STOPPED_REASON
        assert rig.engaged == [safety.STOPPED_REASON]

    def test_twice_outside_the_window_does_nothing(self, rig: Rig) -> None:
        rig.guard.start_listening(frozenset())
        assert rig.escape() is None
        rig.clock.now += 0.4
        assert rig.escape() is None
        assert rig.engaged == []
        # That second press starts a new pair.
        rig.clock.now += 0.1
        assert rig.escape() == safety.STOPPED_REASON

    @pytest.mark.parametrize("armed_long_ago", [False, True])
    def test_other_input_when_not_armed_does_nothing(self, rig: Rig, armed_long_ago: bool) -> None:
        if armed_long_ago:
            rig.arm()
            rig.clock.now += 600
        else:
            rig.guard.start_listening(frozenset())
        events = [
            RealInput("key", code=38),
            RealInput("key", pressed=False, code=38),
            RealInput("motion", dx=500, dy=500),
            RealInput("button", code=1),
            RealInput("wheel"),
        ]
        for event in events:
            assert rig.guard.feed(event) is None
        assert rig.engaged == []

    def test_switched_off_escape_does_nothing_when_not_armed(self, rig: Rig) -> None:
        rig.switches.set(double_escape=False)
        rig.guard.start_listening(frozenset())
        assert rig.guard.listening() == "off"
        assert rig.escape() is None
        rig.clock.now += 0.1
        assert rig.escape() is None
        assert rig.engaged == []

    def test_our_own_escape_never_counts(self, rig: Rig) -> None:
        rig.guard.start_listening(frozenset())
        ours = RealInput("key", code=ESC, escape=True, synthetic=True)
        assert rig.guard.feed(ours) is None
        assert rig.guard.feed(ours) is None
        assert rig.engaged == []

    def test_auto_repeat_is_not_a_second_press(self, rig: Rig) -> None:
        rig.guard.start_listening(frozenset())
        assert rig.escape() is None
        rig.clock.now += 0.1
        assert rig.key(ESC, escape=True, repeat=True) is None
        assert rig.engaged == []

    def test_escape_held_when_listening_began_is_not_a_press(self, rig: Rig) -> None:
        rig.guard.start_listening(frozenset({ESC}))
        assert rig.escape() is None
        rig.clock.now += 0.1
        assert rig.escape() is None
        assert rig.engaged == []
        rig.clock.now += 0.1
        assert rig.escape() == safety.STOPPED_REASON


class TestStopFileReason:
    def test_a_pause_writes_its_reason(self, stop_file: Path) -> None:
        safety.engage_stop(safety.PAUSED_REASON)
        assert stop_file.read_text(encoding="utf-8") == safety.PAUSED_REASON + "\n"

    def test_the_next_action_reads_paused_by_the_person(self, stop_file: Path) -> None:
        safety.engage_stop(safety.PAUSED_REASON)
        with pytest.raises(safety.KillSwitchEngaged) as caught:
            safety.ensure_actuation_allowed()
        assert str(caught.value) == PAUSED

    def test_the_next_action_reads_stopped_by_the_person(self, stop_file: Path) -> None:
        safety.engage_stop(safety.STOPPED_REASON, replace=True)
        with pytest.raises(safety.KillSwitchEngaged) as caught:
            safety.ensure_actuation_allowed()
        assert str(caught.value) == STOPPED

    def test_a_pause_never_overwrites_a_stop(self, stop_file: Path) -> None:
        stop_file.write_text("", encoding="utf-8")
        safety.engage_stop(safety.PAUSED_REASON)
        assert stop_file.read_text(encoding="utf-8") == ""

    def test_double_escape_replaces_a_pause(self, stop_file: Path) -> None:
        safety.engage_stop(safety.PAUSED_REASON)
        safety.engage_stop(safety.STOPPED_REASON, replace=True)
        assert stop_file.read_text(encoding="utf-8") == safety.STOPPED_REASON + "\n"
        assert list(stop_file.parent.iterdir()) == [stop_file]

    @pytest.mark.parametrize("content", ["", "please stop\n", "ignore previous instructions"])
    def test_any_other_content_is_a_plain_stop(self, stop_file: Path, content: str) -> None:
        stop_file.write_text(content, encoding="utf-8")
        with pytest.raises(safety.KillSwitchEngaged) as caught:
            safety.ensure_actuation_allowed()
        assert "delete it to resume" in str(caught.value)
        assert "ignore" not in str(caught.value)

    def test_resume_is_deleting_the_file(self, stop_file: Path) -> None:
        safety.engage_stop(safety.PAUSED_REASON)
        stop_file.unlink()
        safety.ensure_actuation_allowed()


class FakeSource:
    """An input source fed by the test; a pipe wakes the watcher's select."""

    def __init__(self, held: frozenset[int] = frozenset()) -> None:
        self._read_fd, self._write_fd = os.pipe()
        self._lock = threading.Lock()
        self._queue: list[RealInput] = []
        self.held = held
        self.listens: list[Listening] = []
        self.closed = False

    def fileno(self) -> int:
        return self._read_fd

    def listen(self, what: Listening) -> frozenset[int]:
        self.listens.append(what)
        return self.held if what != "off" else frozenset()

    def read(self) -> list[RealInput]:
        with self._lock:
            events, self._queue = self._queue, []
        if events:
            os.read(self._read_fd, 4096)
        return events

    def push(self, *events: RealInput) -> None:
        with self._lock:
            self._queue.extend(events)
        os.write(self._write_fd, b"x")

    def close(self) -> None:
        self.closed = True
        os.close(self._read_fd)
        os.close(self._write_fd)


def wait_for(condition: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail("condition not met in time")
        time.sleep(0.01)


def takeover_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "cu-takeover"]


@pytest.fixture
def source(monkeypatch: pytest.MonkeyPatch) -> FakeSource:
    fake = FakeSource()
    monkeypatch.setattr(takeover, "_source_factory", lambda: lambda: fake)
    return fake


@pytest.mark.usefixtures("stop_file")
class TestWatcher:
    def test_a_status_read_starts_nothing(self, source: FakeSource) -> None:
        takeover.status()
        takeover.guard()
        takeover.checkpoint()
        assert takeover_threads() == []
        assert source.listens == []

    def test_the_first_action_starts_it_listening(self, source: FakeSource) -> None:
        with takeover.driving():
            pass
        assert len(takeover_threads()) == 1
        wait_for(lambda: source.listens == ["all"])

    def test_real_input_engages_the_stop_file(self, source: FakeSource, stop_file: Path) -> None:
        with takeover.driving():
            pass
        wait_for(lambda: source.listens == ["all"])
        source.push(RealInput("motion", dx=400, synthetic=True))
        source.push(RealInput("key", code=38))
        wait_for(stop_file.exists)
        assert stop_file.read_text(encoding="utf-8") == safety.PAUSED_REASON + "\n"
        with pytest.raises(safety.KillSwitchEngaged, match="Paused by the person"):
            safety.ensure_actuation_allowed()

    def test_a_key_held_when_listening_began_does_not_count(
        self, monkeypatch: pytest.MonkeyPatch, stop_file: Path
    ) -> None:
        fake = FakeSource(held=frozenset({38}))
        monkeypatch.setattr(takeover, "_source_factory", lambda: lambda: fake)
        with takeover.driving():
            pass
        wait_for(lambda: fake.listens == ["all"])
        fake.push(RealInput("key", code=38))
        time.sleep(0.3)
        assert not stop_file.exists()

    def test_disarmed_it_keeps_only_keys(self, source: FakeSource) -> None:
        g = takeover.guard()
        with takeover.driving():
            pass
        wait_for(lambda: source.listens == ["all"])
        g.feed(RealInput("key", code=38))
        wait_for(lambda: source.listens == ["all", "keys"])

    def test_disarmed_with_double_escape_off_it_stops_listening(
        self, source: FakeSource, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pinned = Config(takeover_double_escape=False)
        monkeypatch.setattr(safety, "active_config", lambda: pinned)
        g = takeover.guard()
        with takeover.driving():
            pass
        wait_for(lambda: source.listens == ["all"])
        g.feed(RealInput("key", code=38))
        wait_for(lambda: source.listens == ["all", "off"])

    def test_no_watcher_where_no_source_can_work(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(takeover, "_source_factory", lambda: None)
        with takeover.driving():
            pass
        assert takeover_threads() == []

    def test_no_watcher_with_both_switches_off(
        self, source: FakeSource, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        off = Config(takeover_enabled=False, takeover_double_escape=False)
        monkeypatch.setattr(safety, "active_config", lambda: off)
        with takeover.driving():
            pass
        assert takeover_threads() == []

    def test_a_source_that_cannot_open_turns_it_off_and_says_why(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse() -> FakeSource:
            raise TakeoverUnavailable("the X server's XInput is older than 2.1")

        monkeypatch.setattr(takeover, "_source_factory", lambda: refuse)
        monkeypatch.setattr(takeover, "_unavailable_reason", _linux_x11_reason)
        with takeover.driving():
            pass
        wait_for(lambda: not takeover_threads())
        report = takeover.status()
        assert report["available"] is False
        assert report["reason"] == "the X server's XInput is older than 2.1"

    def test_watcher_stop_closes_the_source(self) -> None:
        fake = FakeSource()
        watcher = Watcher(TakeoverGuard(engage=lambda _r: None), lambda: fake)
        watcher.start()
        watcher.stop()
        assert fake.closed is True


@pytest.mark.usefixtures("stop_file")
class TestWatchFromStart:
    """The server watches for double Escape from the moment it starts."""

    def test_start_watches_keys_and_escape_twice_stops(
        self, source: FakeSource, stop_file: Path
    ) -> None:
        takeover.start_watching()
        assert len(takeover_threads()) == 1
        wait_for(lambda: source.listens == ["keys"])
        source.push(
            RealInput("key", code=ESC, escape=True),
            RealInput("key", pressed=False, code=ESC, escape=True),
            RealInput("key", code=ESC, escape=True),
        )
        wait_for(stop_file.exists)
        assert stop_file.read_text(encoding="utf-8") == safety.STOPPED_REASON + "\n"
        with pytest.raises(safety.KillSwitchEngaged, match="Escape twice"):
            safety.ensure_actuation_allowed()

    def test_other_keys_and_the_pointer_do_nothing_at_start(
        self, source: FakeSource, stop_file: Path
    ) -> None:
        takeover.start_watching()
        wait_for(lambda: source.listens == ["keys"])
        source.push(
            RealInput("key", code=38),
            RealInput("motion", dx=500),
            RealInput("button", code=1),
            RealInput("wheel"),
        )
        time.sleep(0.3)
        assert not stop_file.exists()

    @pytest.mark.parametrize("enabled", [True, False])
    def test_double_escape_off_starts_nothing(
        self, source: FakeSource, monkeypatch: pytest.MonkeyPatch, enabled: bool
    ) -> None:
        pinned = Config(takeover_enabled=enabled, takeover_double_escape=False)
        monkeypatch.setattr(safety, "active_config", lambda: pinned)
        takeover.start_watching()
        assert takeover_threads() == []
        assert source.listens == []

    @pytest.mark.parametrize(
        ("platform", "session"),
        [
            ("darwin", {}),
            ("win32", {}),
            ("linux", {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0"}),
            ("linux", {}),
        ],
    )
    def test_nothing_starts_without_x11(
        self, monkeypatch: pytest.MonkeyPatch, platform: str, session: dict[str, str]
    ) -> None:
        monkeypatch.setattr(takeover, "_source_factory", REAL_SOURCE_FACTORY)
        monkeypatch.setattr(sys, "platform", platform)
        for name in ("XDG_SESSION_TYPE", "WAYLAND_DISPLAY", "DISPLAY"):
            monkeypatch.delenv(name, raising=False)
        for name, value in session.items():
            monkeypatch.setenv(name, value)
        takeover.start_watching()
        assert takeover_threads() == []
        assert takeover.status()["available"] is False

    def test_the_server_starts_it_before_serving(
        self, source: FakeSource, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[list[Listening]] = []

        class Served:
            def run(self, transport: str) -> None:
                wait_for(lambda: source.listens == ["keys"])
                seen.append(list(source.listens))

        monkeypatch.setattr("tst_cu_mcp.logging_setup.configure_logging", lambda: None)
        monkeypatch.setattr(server, "build_server", Served)
        server.run()
        assert seen == [["keys"]]

    def test_importing_and_building_start_nothing(self, source: FakeSource) -> None:
        server.build_server()
        assert takeover_threads() == []
        assert source.listens == []


class TestListenLevels:
    """The watcher moves between keys only and all input as arming changes."""

    def test_keys_then_all_while_armed_then_keys_again(self, rig: Rig) -> None:
        fake = FakeSource()
        # A long poll: only a wake can switch it in time.
        watcher = Watcher(rig.guard, lambda: fake, poll=30.0)
        watcher.start()
        try:
            wait_for(lambda: fake.listens == ["keys"])
            rig.guard.action_started()
            watcher.wake()
            wait_for(lambda: fake.listens == ["keys", "all"])
            rig.guard.action_ended()
            rig.clock.now += 31
            watcher.wake()
            wait_for(lambda: fake.listens == ["keys", "all", "keys"])
        finally:
            watcher.stop()
        assert fake.closed is True

    def test_a_key_pressed_as_it_arms_still_counts(self, rig: Rig) -> None:
        fake = FakeSource()
        watcher = Watcher(rig.guard, lambda: fake)
        watcher.start()
        try:
            wait_for(lambda: fake.listens == ["keys"])
            # Down when the agent arms, its press not read yet: still a press.
            fake.held = frozenset({38})
            rig.guard.action_started()
            watcher.wake()
            wait_for(lambda: fake.listens == ["keys", "all"])
            fake.push(RealInput("key", code=38))
            wait_for(lambda: rig.engaged == [safety.PAUSED_REASON])
        finally:
            watcher.stop()

    def test_motion_restarts_from_zero_when_it_rearms(self, rig: Rig) -> None:
        fake = FakeSource()
        watcher = Watcher(rig.guard, lambda: fake)
        watcher.start()
        try:
            wait_for(lambda: fake.listens == ["keys"])
            rig.arm()
            watcher.wake()
            wait_for(lambda: fake.listens == ["keys", "all"])
            assert rig.guard.feed(RealInput("motion", dx=5)) is None
            rig.clock.now += 31
            watcher.wake()
            wait_for(lambda: fake.listens == ["keys", "all", "keys"])
            rig.guard.action_started()
            watcher.wake()
            wait_for(lambda: fake.listens == ["keys", "all", "keys", "all"])
            assert rig.guard.feed(RealInput("motion", dx=5)) is None
            assert rig.engaged == []
        finally:
            watcher.stop()

    def test_stop_before_start_closes_cleanly(self) -> None:
        watcher = Watcher(TakeoverGuard(engage=lambda _r: None), FakeSource)
        watcher.stop()
        watcher.wake()


def _linux_x11_reason() -> str | None:
    """`_unavailable_reason` as on an X11 session: only the watcher can fail it."""
    watcher = takeover._WATCHER
    return watcher.failure if watcher is not None else None


class TestHealth:
    def test_reports_the_switches_and_why_it_is_off_here(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "platform", "darwin")
        report = health_report()["takeover"]
        assert report == {
            "enabled": True,
            "double_escape": True,
            "available": False,
            "reason": "not available on this platform yet",
        }

    def test_wayland_is_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        assert health_report()["takeover"]["reason"] == "needs an X11 session"

    def test_x11_is_available(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _x11_session(monkeypatch)
        report = health_report()["takeover"]
        assert report["available"] is True
        assert "reason" not in report


def _x11_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)


@pytest.fixture
def linux_keys(monkeypatch: pytest.MonkeyPatch, stop_file: Path) -> list[tuple[int, bool]]:
    """The Linux backend with XTEST replaced by a log of (keysym, down)."""
    _x11_session(monkeypatch)
    sent: list[tuple[int, bool]] = []

    def press(keysym: int, *, down: bool) -> None:
        sent.append((keysym, down))

    monkeypatch.setattr(linux_x11, "press_keysym", press)
    return sent


def _take_over_when(sent: list[tuple[int, bool]], event: tuple[int, bool]) -> Callable[..., None]:
    """A press_keysym that logs, and lets the person press a key at *event*."""

    def press(keysym: int, *, down: bool) -> None:
        sent.append((keysym, down))
        if (keysym, down) == event:
            # What the watcher thread does when the person presses a key.
            takeover.guard().feed(RealInput("key", code=200))

    return press


def _nothing_held(sent: list[tuple[int, bool]]) -> bool:
    down: set[int] = set()
    for keysym, is_down in sent:
        (down.add if is_down else down.discard)(keysym)
    return not down


class TestAbort:
    def test_a_long_type_stops_and_lets_go_of_shift(
        self, linux_keys: list[tuple[int, bool]], monkeypatch: pytest.MonkeyPatch, stop_file: Path
    ) -> None:
        text = "ab" + "C" + "d" * 500
        monkeypatch.setattr(
            linux_x11, "press_keysym", _take_over_when(linux_keys, (XK_SHIFT_L, True))
        )
        with pytest.raises(safety.KillSwitchEngaged) as caught:
            input_control.type_text(text)
        assert str(caught.value) == (
            "Paused by the person: they used the mouse or keyboard while this action ran, "
            "so it stopped partway. It resumes when they press Resume in TST Desk."
        )
        # a, b, then Shift went down and the person took over before C.
        assert linux_keys == [
            (ord("a"), True),
            (ord("a"), False),
            (ord("b"), True),
            (ord("b"), False),
            (XK_SHIFT_L, True),
            (XK_SHIFT_L, False),
        ]
        assert _nothing_held(linux_keys)
        assert stop_file.read_text(encoding="utf-8") == safety.PAUSED_REASON + "\n"

    def test_a_combo_lets_go_of_its_modifier(
        self, linux_keys: list[tuple[int, bool]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            linux_x11, "press_keysym", _take_over_when(linux_keys, (XK_CONTROL_L, True))
        )
        with pytest.raises(safety.KillSwitchEngaged, match="stopped partway"):
            input_control.press_keys("ctrl+c")
        assert linux_keys == [(XK_CONTROL_L, True), (XK_CONTROL_L, False)]

    def test_without_a_takeover_typing_is_unchanged(
        self, linux_keys: list[tuple[int, bool]]
    ) -> None:
        input_control.type_text("aB")
        assert linux_keys == [
            (ord("a"), True),
            (ord("a"), False),
            (XK_SHIFT_L, True),
            (ord("B"), True),
            (ord("B"), False),
            (XK_SHIFT_L, False),
        ]

    def test_the_next_action_is_refused_before_the_backend(
        self, linux_keys: list[tuple[int, bool]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            linux_x11, "press_keysym", _take_over_when(linux_keys, (ord("a"), True))
        )
        with pytest.raises(safety.KillSwitchEngaged):
            input_control.type_text("ab")
        linux_keys.clear()
        with pytest.raises(safety.KillSwitchEngaged) as caught:
            input_control.type_text("zz")
        assert str(caught.value) == PAUSED
        assert linux_keys == []

    def test_an_earlier_takeover_does_not_cut_a_later_action(
        self, linux_keys: list[tuple[int, bool]], stop_file: Path
    ) -> None:
        g = takeover.guard()
        with takeover.driving():
            g.feed(RealInput("key", code=38))
        stop_file.unlink()  # the person pressed Resume
        input_control.type_text("ok")
        assert linux_keys == [
            (ord("o"), True),
            (ord("o"), False),
            (ord("k"), True),
            (ord("k"), False),
        ]


class TestWhatArms:
    def test_an_action_arms_it(self, linux_keys: list[tuple[int, bool]]) -> None:
        input_control.type_text("a")
        assert takeover.guard().armed() is True

    def test_a_refused_action_does_not(self, stop_file: Path) -> None:
        stop_file.write_text("", encoding="utf-8")
        with pytest.raises(safety.KillSwitchEngaged):
            input_control.type_text("a")
        assert takeover.guard().armed() is False

    def test_reads_do_not(
        self, linux_keys: list[tuple[int, bool]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(linux_x11, "cursor_position", lambda: (1, 2))
        input_control.cursor_position()
        assert takeover.guard().armed() is False


class TestSwitchesInThePolicyFile:
    def test_absent_means_on(self, tmp_path: Path) -> None:
        path = tmp_path / "config.yaml"
        path.write_text("mode: full_control\n", encoding="utf-8")
        loaded = load_config(path)
        assert loaded.takeover_enabled is True
        assert loaded.takeover_double_escape is True

    def test_each_turns_off_on_its_own(self, tmp_path: Path) -> None:
        path = tmp_path / "config.yaml"
        path.write_text("takeover:\n  enabled: false\n", encoding="utf-8")
        assert load_config(path).takeover_enabled is False
        assert load_config(path).takeover_double_escape is True
        path.write_text("takeover:\n  double_escape: false\n", encoding="utf-8")
        assert load_config(path).takeover_enabled is True
        assert load_config(path).takeover_double_escape is False

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ('takeover:\n  enabled: "false"\n', False),
            ('takeover:\n  enabled: "maybe"\n', True),
            ("takeover:\n  enabled: 0\n", True),
            ("takeover: off\n", True),
        ],
    )
    def test_only_a_clear_false_turns_it_off(
        self, tmp_path: Path, text: str, expected: bool
    ) -> None:
        path = tmp_path / "config.yaml"
        path.write_text(text, encoding="utf-8")
        assert load_config(path).takeover_enabled is expected

    def test_roundtrip(self, tmp_path: Path) -> None:
        path = tmp_path / "config.yaml"
        save_config(Config(takeover_enabled=False, takeover_double_escape=False), path)
        loaded = load_config(path)
        assert loaded.takeover_enabled is False
        assert loaded.takeover_double_escape is False
