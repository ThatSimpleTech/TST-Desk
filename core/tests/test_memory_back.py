"""The engine hands freed memory back to the system (TD-5572)."""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
import threading

import pytest

from tstd import memory_back
from tstd.memory_back import MemoryBack

needs_glibc = pytest.mark.skipif(memory_back._glibc() is None, reason="glibc alone has the call")

#: Fills a heap from many small pieces and frees all but every thousandth.
_BUSY = """
import re
from pathlib import Path
from tstd import memory_back

def held():
    return int(re.search(r"RssAnon:\\s+(\\d+)", Path("/proc/self/status").read_text())[1])

pieces = [bytes(2000 + i % 500) for i in range(40_000)]
kept = pieces[::1000]
del pieces
before = held()
memory_back.give_back()
print(before - held())
"""


@needs_glibc
def test_what_python_freed_goes_back() -> None:
    printed = subprocess.run(
        [sys.executable, "-c", _BUSY], capture_output=True, text=True, check=True
    ).stdout
    assert int(printed) > 40_000  # KB of the 90 MB


@needs_glibc
def test_threads_share_two_heaps() -> None:
    code = """
import threading
from pathlib import Path
from tstd import memory_back
memory_back.share_heaps()
done = threading.Barrier(9)
def work():
    kept = [bytes(3000) for _ in range(50)]
    done.wait()
    done.wait()
for _ in range(8):
    threading.Thread(target=work, daemon=True).start()
done.wait()
print(Path("/proc/self/maps").read_text())
done.wait()
"""
    maps = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    # A heap of a thread begins at a multiple of 64 MB.
    heaps = [m[1] for m in re.finditer(r"^([0-9a-f]+)-[0-9a-f]+ rw-p 0+ 00:00 0 *$", maps, re.M)]
    assert sum(int(start, 16) % (64 << 20) == 0 for start in heaps) <= 1


async def test_it_waits_until_the_work_is_over(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[str] = []
    done = asyncio.Event()
    loop = asyncio.get_running_loop()

    def give_back() -> None:
        given.append(threading.current_thread().name)
        loop.call_soon_threadsafe(done.set)

    monkeypatch.setattr(memory_back, "give_back", give_back)
    monkeypatch.setattr(memory_back, "_QUIET_SECONDS", 0.05)
    back = MemoryBack()
    for _ in range(5):
        back.soon()
        await asyncio.sleep(0.01)
    assert given == []
    await asyncio.wait_for(done.wait(), 5)
    assert len(given) == 1
    assert given[0] != threading.main_thread().name

    back.soon()
    back.stop()
    await asyncio.sleep(0.1)
    assert len(given) == 1


def test_elsewhere_it_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memory_back, "_glibc", lambda: None)
    memory_back.share_heaps()
    memory_back.give_back()
