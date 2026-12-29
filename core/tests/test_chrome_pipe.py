"""The pipe to the agent's Chrome, on Linux and macOS for real, on Windows in parts (TD-5591)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tstd.browser import chrome_pipe
from tstd.browser.chrome_pipe import ChromePipe, PipeClosed, Refused, spawn_windows

posix = pytest.mark.skipif(sys.platform == "win32", reason="descriptors 3 and 4")

ECHO = """
    import json, os, sys
    def tell(**message):
        left = json.dumps(message).encode() + b"\\0"
        while left:
            left = left[os.write(4, left):]
    buffer = b""
    while chunk := os.read(3, 65536):
        *lines, buffer = (buffer + chunk).split(b"\\0")
        for line in lines:
            asked = json.loads(line)
            do, given = asked["method"], asked["params"]
            if do == "refuse":
                tell(id=asked["id"], error={"code": 1, "message": "no such thing"})
            elif do == "die":
                sys.stderr.write("I had enough")
                sys.exit(1)
            elif do == "event":
                tell(method="Something.happened", params=given, sessionId=asked["sessionId"])
            elif do != "silence":
                tell(id=asked["id"], result={"got": given, "fds": sorted(
                    int(fd) for fd in os.listdir("/dev/fd") if os.path.exists("/dev/fd/" + fd)
                ), "leader": os.getpgid(0) == os.getpid()})
"""


async def start(tmp_path: Path) -> ChromePipe:
    script = tmp_path / "echo.py"
    script.write_text(textwrap.dedent(ECHO))
    return await ChromePipe.start(
        [sys.executable, str(script)], dict(os.environ), tmp_path / "said.txt"
    )


@posix
async def test_messages_of_any_size_go_both_ways(tmp_path: Path) -> None:
    pipe = await start(tmp_path)
    try:
        long = "é" * 700_000
        answers = await asyncio.gather(
            pipe.ask("echo", {"text": long}), pipe.ask("echo", {"text": "short\0end"})
        )
        assert [answer["got"]["text"] for answer in answers] == [long, "short\0end"]
        assert answers[0]["leader"]
        # Nothing of the engine's is handed on: 0, 1, 2, the two pipes, and the listing itself.
        assert len(answers[1]["fds"]) <= 6
        with pytest.raises(Refused, match="refuse: no such thing"):
            await pipe.ask("refuse")
    finally:
        await pipe.end()
    with pytest.raises(PipeClosed):
        await pipe.ask("echo")


@posix
async def test_events_come_with_their_session(tmp_path: Path) -> None:
    pipe = await start(tmp_path)
    seen: asyncio.Queue[tuple[Any, ...]] = asyncio.Queue()
    pipe.listen(lambda *event: seen.put_nowait(event))
    pipe.post("event", {"a": 1}, "s-1")
    assert await asyncio.wait_for(seen.get(), 10) == ("s-1", "Something.happened", {"a": 1})
    await pipe.end()


@posix
async def test_whoever_waits_is_told_when_the_browser_goes(tmp_path: Path) -> None:
    pipe = await start(tmp_path)
    waiting = asyncio.create_task(pipe.ask("silence"))
    await pipe.ask("echo")
    pipe.post("die")
    with pytest.raises(PipeClosed) as gone:
        await asyncio.wait_for(waiting, 10)
    assert gone.value.last_words == "I had enough"
    assert not pipe.alive
    await pipe.end()
    with pytest.raises(ProcessLookupError):
        os.kill(pipe.pid, 0)


@posix
async def test_what_was_asked_of_a_page_that_is_gone(tmp_path: Path) -> None:
    pipe = await start(tmp_path)
    one, two = (asyncio.create_task(pipe.ask("silence", None, s)) for s in ("s-1", "s-2"))
    await pipe.ask("echo")
    pipe.give_up("s-1", "The page crashed.")
    with pytest.raises(Refused, match="crashed"):
        await one
    assert not two.done()
    await pipe.end()
    with pytest.raises(PipeClosed):
        await two


@posix
async def test_a_program_that_isnt_there(tmp_path: Path) -> None:
    before = len(os.listdir("/dev/fd"))
    with pytest.raises(OSError):
        await ChromePipe.start([str(tmp_path / "none")], {}, tmp_path / "said.txt")
    assert len(os.listdir("/dev/fd")) == before


def test_windows_is_told_the_two_handles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Written, not tried: only what it hands to Windows is looked at here."""
    started: dict[str, Any] = {}

    class Started:
        pid = 77

        def __init__(self, command: list[str], **how: Any) -> None:
            started.update(how, command=command)

    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(get_osfhandle=lambda fd: fd + 1000))
    inherited: list[tuple[int, bool]] = []
    monkeypatch.setattr(
        os, "set_handle_inheritable", lambda h, on: inherited.append((h, on)), raising=False
    )
    monkeypatch.setattr(
        chrome_pipe,
        "subprocess",
        SimpleNamespace(
            Popen=Started,
            DEVNULL=subprocess.DEVNULL,
            STARTUPINFO=lambda **given: given,
            CREATE_NO_WINDOW=1,
            CREATE_NEW_PROCESS_GROUP=2,
        ),
    )
    process, ours_out, ours_in = spawn_windows(["chrome.exe", "--x"], {"A": "b"}, tmp_path / "said")
    handles = started["startupinfo"]["lpAttributeList"]["handle_list"]
    assert started["command"] == [
        "chrome.exe",
        "--x",
        f"--remote-debugging-io-pipes={handles[0]},{handles[1]}",
    ]
    assert inherited == [(handles[0], True), (handles[1], True)]
    assert started["env"] == {"A": "b"}
    assert started["creationflags"] == 3
    assert process.pid == 77
    # What the browser has is closed here, what is ours is open.
    for fd in (ours_out, ours_in):
        os.fstat(fd)
        os.close(fd)
    for handle in handles:
        with pytest.raises(OSError):
            os.fstat(handle - 1000)
