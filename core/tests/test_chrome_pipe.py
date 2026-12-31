"""The pipe to the agent's Chrome, on Linux and macOS for real, on Windows in parts (TD-5591)."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tstd.browser import chrome_pipe
from tstd.browser.chrome_pipe import ChromePipe, PipeClosed, Refused, spawn_windows
from tstd.browser.protocol import TINY_PNG_B64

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
            elif do == "rlimit_core":
                import resource
                limits = list(resource.getrlimit(resource.RLIMIT_CORE))
                tell(id=asked["id"], result={"core": limits})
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
async def test_stop_while_a_program_is_being_started_ends_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    begun: list[int] = []
    spawn = chrome_pipe.spawn_posix

    def slowly(*how: Any) -> Any:
        started = spawn(*how)
        begun.append(started[0].pid)
        time.sleep(0.3)
        return started

    monkeypatch.setattr(chrome_pipe, "spawn_posix", slowly)
    starting = asyncio.create_task(start(tmp_path))
    async with asyncio.timeout(10):
        while not begun:  # noqa: ASYNC110 - it is begun in a thread
            await asyncio.sleep(0.01)
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting
    with pytest.raises(ProcessLookupError):
        os.kill(begun[0], 0)


@posix
async def test_the_browsers_going_is_told_once_and_not_when_it_was_asked_to(
    tmp_path: Path,
) -> None:
    gone: list[str] = []
    for asked_to in (True, False):
        pipe = await start(tmp_path)
        pipe.listen(lambda *_event: None, lambda why: gone.append(str(why)))
        await pipe.ask("echo")
        if not asked_to:
            pipe.post("die")
            async with asyncio.timeout(10):
                while pipe.alive:  # noqa: ASYNC110 - told by nothing else
                    await asyncio.sleep(0.01)
        await pipe.end()
    assert gone == ["The browser ended. Its exit code was 1. It said: I had enough"]


@posix
async def test_a_file_goes_along_in_pieces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chrome_pipe, "PIECE_BYTES", 3000)
    content = bytes(range(256)) * 50 + b"!"
    pipe = await start(tmp_path)
    try:
        file = io.BytesIO(content)
        got = (await pipe.ask("echo", {"requestId": "7"}, "s-1", file))["got"]
        assert got["requestId"] == "7"
        assert base64.b64decode(got["body"]) == content
        assert file.closed
    finally:
        await pipe.end()
    sent = {"id": 1, "method": "m", "params": {"a": "\0"}, "sessionId": "s"}
    pieces = list(chrome_pipe.pieces_of(sent, io.BytesIO(content)))
    assert max(map(len, pieces)) == 4000
    whole = json.loads(b"".join(pieces).removesuffix(b"\0"))
    assert (whole["params"]["a"], whole["sessionId"]) == ("\0", "s")


def test_a_long_picture_is_unpacked_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    line = b'{"id":7,"result":{"data":"' + TINY_PNG_B64.encode() + b'"},"sessionId":"s"}'
    assert chrome_pipe.message_in(line)["result"]["data"] == TINY_PNG_B64
    monkeypatch.setattr(chrome_pipe, "LONG_MESSAGE", 10)
    monkeypatch.setattr(chrome_pipe, "PIECE_BYTES", 9)
    png = base64.b64decode(TINY_PNG_B64)
    assert chrome_pipe.message_in(line) == {"id": 7, "result": {"data": png}, "sessionId": "s"}
    other = b'{"method":"X.y","params":{"data":"' + TINY_PNG_B64.encode() + b'"}}'
    assert chrome_pipe.message_in(other)["params"]["data"] == TINY_PNG_B64


def test_what_of_its_words_is_a_reason() -> None:
    bus = "[1:2:1228/195046.5:ERROR:dbus/bus.cc:405] Failed to connect to the bus: nothing there"
    card = "[1:1:1228/195047.5:ERROR:gpu/x.cc:4] GPU stall due to ReadPixels"
    end = "[1:1:1228/195048.5:FATAL:chrome/y.cc:3] Socket path too long"
    daily = "\n".join([bus, card, bus])
    assert chrome_pipe.reason_in(daily) == ""
    # One that didn't start wrote little else.
    assert chrome_pipe.reason_in(daily, errors=True) == "GPU stall due to ReadPixels"
    assert chrome_pipe.reason_in(f"{daily}\n{end}\n{bus}") == "Socket path too long"
    many = "\n".join(f"line {number} of what it had to say about its end" for number in range(50))
    lines = chrome_pipe.reason_in(f"{bus}\n{many}").split("\n")
    assert lines[-1].startswith("line 49 ") and lines[0].startswith("line ")
    assert len("".join(lines)) <= chrome_pipe.LAST_WORDS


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


@posix
async def test_inheritable_descriptors_do_not_leak_to_child(tmp_path: Path) -> None:
    leaked_fds: list[int] = []
    try:
        for _ in range(5):
            r, w = os.pipe()
            os.close(w)
            os.set_inheritable(r, True)
            leaked_fds.append(r)
        pipe = await start(tmp_path)
        try:
            answer = await pipe.ask("echo", {"ok": True})
            child_fds = set(answer["fds"])
            assert len(child_fds) <= 6
            assert not (child_fds & set(leaked_fds))
        finally:
            await pipe.end()
    finally:
        for fd in leaked_fds:
            os.close(fd)


@posix
async def test_child_gets_zero_core_dump_limit(tmp_path: Path) -> None:
    import resource

    orig_soft, orig_hard = resource.getrlimit(resource.RLIMIT_CORE)
    if orig_hard == 0:
        pytest.skip("hard RLIMIT_CORE is 0; cannot raise soft limit")
    raised = min(1024 * 1024, orig_hard) if orig_hard > 0 else 1024 * 1024
    resource.setrlimit(resource.RLIMIT_CORE, (raised, orig_hard))
    try:
        pipe = await start(tmp_path)
        try:
            answer = await pipe.ask("rlimit_core")
            assert answer["core"][0] == 0
        finally:
            await pipe.end()
        assert resource.getrlimit(resource.RLIMIT_CORE) == (raised, orig_hard)
        with pytest.raises(OSError):
            await ChromePipe.start([str(tmp_path / "none")], {}, tmp_path / "said-missing.txt")
        assert resource.getrlimit(resource.RLIMIT_CORE) == (raised, orig_hard)
    finally:
        resource.setrlimit(resource.RLIMIT_CORE, (orig_soft, orig_hard))
