"""An X failure never ends the process that drives the desktop (TD-5539).

Xlib's own answer to an error is ``exit(1)``, and the packaged Linux app runs
this library inside its engine. So each check here is a child process on an
Xvfb display of its own, and what is asserted is that the child is still there.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="X11 is a Linux path here"),
    pytest.mark.skipif(shutil.which("Xvfb") is None, reason="Xvfb is not installed"),
]


@contextmanager
def _xvfb(*name: str) -> Iterator[tuple[str, subprocess.Popen[bytes]]]:
    """An X server of our own, on a free display number or on ``name``, and its name."""
    read_end, write_end = os.pipe()
    size = ["-screen", "0", "1280x800x24", "-nolisten", "tcp"]
    server = subprocess.Popen(
        ["Xvfb", *name, "-displayfd", str(write_end), *size],
        pass_fds=(write_end,),
        stderr=subprocess.DEVNULL,
    )
    os.close(write_end)
    try:
        with os.fdopen(read_end, "rb") as chosen:
            number = chosen.readline().decode().strip()
        assert number, "Xvfb did not start"
        yield f":{number}", server
    finally:
        server.kill()
        server.wait()


@pytest.fixture(scope="module")
def display() -> Iterator[str]:
    with _xvfb() as (name, _server):
        yield name


def _env(display: str, home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in {"WAYLAND_DISPLAY", "XAUTHORITY"}}
    return env | {
        "DISPLAY": display,
        "XDG_SESSION_TYPE": "x11",
        "HOME": str(home),
        "TST_CU_MCP_OVERLAY": "1",
        # Xlib's own memory above 4 GB, where the packaged engine has it: a
        # pointer passed as a 32-bit int only fails there, not in every Python.
        "MALLOC_MMAP_THRESHOLD_": "128",
    }


def _run(code: str, display: str, home: Path) -> str:
    """Run ``code`` in a child on ``display``; its output, once it ended by itself."""
    done = subprocess.run(
        [sys.executable, "-c", code],
        env=_env(display, home),
        capture_output=True,
        text=True,
        timeout=100,
    )
    assert done.returncode == 0, f"the process ended with {done.returncode}: {done.stderr[-600:]}"
    return done.stdout


#: Windows opened and closed on a connection of their own, as another program's
#: are, and named to the root as the window manager would.
_WINDOWS = """
import ctypes, threading, time
from ctypes import c_char_p, c_int, c_uint, c_ulong, c_void_p
lib = ctypes.CDLL("libX11.so.6")
lib.XOpenDisplay.restype = c_void_p
lib.XOpenDisplay.argtypes = [c_char_p]
lib.XDefaultRootWindow.restype = c_ulong
lib.XDefaultRootWindow.argtypes = [c_void_p]
lib.XCreateSimpleWindow.restype = c_ulong
lib.XCreateSimpleWindow.argtypes = [
    c_void_p, c_ulong, c_int, c_int, c_uint, c_uint, c_uint, c_ulong, c_ulong]
lib.XInternAtom.restype = c_ulong
lib.XInternAtom.argtypes = [c_void_p, c_char_p, c_int]
lib.XChangeProperty.argtypes = [
    c_void_p, c_ulong, c_ulong, c_ulong, c_int, c_int, c_void_p, c_int]
lib.XMapWindow.argtypes = lib.XDestroyWindow.argtypes = [c_void_p, c_ulong]
lib.XSync.argtypes = [c_void_p, c_int]
other = lib.XOpenDisplay(None)
root = lib.XDefaultRootWindow(other)
active, stacking = (
    lib.XInternAtom(other, name, 0)
    for name in (b"_NET_ACTIVE_WINDOW", b"_NET_CLIENT_LIST_STACKING"))

def name_to_root(window):
    value = ctypes.byref(c_ulong(window))
    for atom in (active, stacking):
        lib.XChangeProperty(other, root, atom, 33, 32, 0, value, 1)

def open_window():
    window = lib.XCreateSimpleWindow(other, root, 50, 50, 300, 200, 0, 0, 0)
    lib.XMapWindow(other, window)
    name_to_root(window)
    lib.XSync(other, 0)
    return window

def close_window(window):
    lib.XDestroyWindow(other, window)
    lib.XSync(other, 0)
"""

_READ_WHILE_CLOSING = (
    _WINDOWS
    + """
from tst_cu_mcp.backends import linux_x11
closed = 0
def churn():
    global closed
    while closed < 400:
        close_window(open_window())
        closed += 1
closer = threading.Thread(target=churn)
closer.start()
reads = 0
while closer.is_alive():
    linux_x11.foreground_window()
    linux_x11.visible_windows()
    linux_x11.window_at_point(60, 60)
    reads += 1
print(closed, reads)
"""
)

_READ_CLOSED = (
    _WINDOWS
    + """
from tst_cu_mcp.backends import linux_x11
window = open_window()
before = linux_x11.foreground_window()
assert (before.width, before.height) == (300, 200), before
close_window(window)
after = linux_x11.foreground_window()
assert (after.title, after.pid, after.width) == ("", 0, 0), after
assert linux_x11.visible_windows() == []
print("read")
"""
)

_RING = """
import io, sys, time
from PIL import Image
from tst_cu_mcp import takeover
from tst_cu_mcp.backends import linux_x11
from tst_cu_mcp.overlay.linux import LinuxOverlay
from tst_cu_mcp.overlay.style import INSET_PX, LIGHT_RUST_RGB

def edge():
    png = linux_x11.capture_png((0, 0, 1280, 800))
    return Image.open(io.BytesIO(png)).convert("RGB").getpixel((640, INSET_PX))
"""

_LIGHT_RING = (
    _RING
    + """
ring = LinuxOverlay()
ring.begin_session()
ring.activity()
time.sleep(0.3)
assert not ring.degraded
assert edge() == LIGHT_RUST_RGB, edge()
with ring.grab_hidden():
    time.sleep(0.05)
    assert edge() != LIGHT_RUST_RGB
ring.end_session()
ring.shutdown()
print("lit")
"""
)

_DISPLAY_GOES = (
    _RING
    + """
ring = LinuxOverlay()
ring.activity()
linux_x11.foreground_window()
with takeover.driving():
    time.sleep(0.3)
    assert takeover.status()["available"], takeover.status()
    print("ready", flush=True)
    sys.stdin.readline()
    until = time.monotonic() + 1.5
    refused = 0
    while time.monotonic() < until:
        ring.activity()
        for read in (linux_x11.visible_windows, linux_x11.list_raw_displays):
            try:
                read()
            except RuntimeError as exc:
                assert "cannot open an X11 display" in str(exc), exc
                refused += 1
        time.sleep(0.01)
print(refused, takeover.status()["available"], flush=True)

sys.stdin.readline()
with takeover.driving():
    ring.activity()
    time.sleep(0.3)
    print(edge() == LIGHT_RUST_RGB, takeover.status()["available"], flush=True)
ring.shutdown()
"""
)


def test_hundreds_of_windows_close_while_they_are_read(display: str, tmp_path: Path) -> None:
    closed, reads = _run(_READ_WHILE_CLOSING, display, tmp_path).split()
    assert int(closed) == 400
    assert int(reads) > 0


def test_a_window_closed_before_the_read_reads_as_none(display: str, tmp_path: Path) -> None:
    assert _run(_READ_CLOSED, display, tmp_path).split() == ["read"]


def test_the_ring_lights_and_goes_out_ten_times(display: str, tmp_path: Path) -> None:
    for _ in range(10):
        assert _run(_LIGHT_RING, display, tmp_path).split() == ["lit"]


def test_the_process_outlives_its_display(tmp_path: Path) -> None:
    """The X server ends (a logout) while the ring is lit and input is watched.

    Nobody drives with no ring, or unwatched, on the display that comes next.
    """
    with _xvfb() as (name, server):
        child = subprocess.Popen(
            [sys.executable, "-c", _DISPLAY_GOES],
            env=_env(name, tmp_path),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert child.stdin is not None and child.stdout is not None
            assert child.stdout.readline() == "ready\n"
            server.kill()
            server.wait()
            child.stdin.write("gone\n")
            child.stdin.flush()
            while_gone = child.stdout.readline().split()
            with _xvfb(name):
                after, err = child.communicate("back\n", timeout=30)
        finally:
            child.kill()
            child.wait()
    assert child.returncode == 0, f"ended with {child.returncode}: {err[-600:]}"
    refused, watched = while_gone
    assert int(refused) > 0
    assert watched == "False"
    assert after.split() == ["True", "True"]
