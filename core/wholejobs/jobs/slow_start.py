"""A start that takes long, and the sign by which the app knows a slow engine from a dead one."""

import asyncio
import contextlib
import json
import time
from pathlib import Path

from wholejobs import Job, equal, job, say, true, wait

#: So long the outer app waits for a count that stands still; then it ends the engine.
PATIENCE_S = 30.0
#: A server of tools that needs its time, once there is a file that says so.
TOOLS = """#!/usr/bin/python3
import json, os, sys, time
for line in sys.stdin:
    asked = json.loads(line)
    if "id" not in asked:
        continue
    answer = {"jsonrpc": "2.0", "id": asked["id"]}
    if asked["method"] == "initialize":
        if os.path.exists(os.path.expanduser("~/slow")):
            time.sleep(18)
        answer["result"] = {
            "protocolVersion": asked["params"]["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "tools", "version": "1"},
        }
    elif asked["method"] == "tools/list":
        answer["result"] = {"tools": []}
    else:
        answer["error"] = {"code": -32601, "message": "not known here"}
    print(json.dumps(answer), flush=True)
"""


def _count(sign: Path) -> int | None:
    """What the engine has done so far, as its sign tells; none once the sign is gone."""
    while sign.exists():
        with contextlib.suppress(OSError, ValueError):  # it is being written anew
            return int(json.loads(sign.read_text())["progress"])
    return None


async def _longest_still(sign: Path) -> float:
    """Read the sign as the app does until it is gone; how long its count stood still at most."""
    last, since, longest = -1, time.monotonic(), 0.0
    while (count := _count(sign)) is not None:
        if count != last:
            last, since = count, time.monotonic()
        longest = max(longest, time.monotonic() - since)
        await asyncio.sleep(0.1)
    return longest


@job(
    "While the engine wakes a chat for long, its count goes on, and the app does not give it up.",
    limit=400,
    long=True,
)
async def slow_start_gives_signs(j: Job) -> None:
    j.program("tools", TOOLS)
    j.model.will(say(wait("the window is there"), "Hello."))
    window = await j.open_chat()
    for name in ("one", "two"):  # one alone would be given up before the app loses its patience
        server = {"id": name, "transport": "stdio", "command": ["tools"]}
        await window.ask("set_mcp_server", "setup_state", **server)
    # The chat waits for its model's server, so the engine wakes it at the start: nobody has to
    # open it for its turn to go on. Five tries come first, unless the person wants fewer.
    path = ["provider_retry", "max_retries"]
    await window.ask("set_config_value", "config_editor", path=path, value=1)
    await j.model.stop()
    await window.write("Hello.")
    await window.wait("provider_retry", fits=lambda m: m["waiting"], seconds=90)
    await j.engine.end()
    await window.closed()
    await j.model.start()

    # One after the other the servers of tools take longer now than the app waits for a count.
    (j.home / "slow").touch()
    await j.engine.start()
    still = await _longest_still(j.data / "starting.json")
    true(still < PATIENCE_S, f"the count in starting.json stood still for {still:.0f} s")
    await j.model.waits("the window is there")
    await j.saved()
    await window.connect()
    await window.greet()
    await window.show(window.chat, window.last_seq() + 1)
    # The engine can leave out what is said the moment a chat opens; after a question it is there.
    await window.ask("list_sessions", "session_list")
    j.model.go_on("the window is there")
    await window.end()
    equal(window.answer(), "Hello.", "the answer after the long start")
