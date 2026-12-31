"""The computer does not go to sleep while an agent works."""

import asyncio
import os
import signal
from pathlib import Path

from wholejobs import Job, box, call, equal, job, say, true, wait

#: What a Linux computer has for it. This one writes down with which words it was started.
INHIBIT = f"""#!/bin/sh
echo "$*" >> {box.HOME}/asked-to-stay-awake
exec cat
"""
#: The engine lets go half a minute after the last work, and looks every quarter of one.
LONGEST_S = 60


def _holders() -> int:
    """How many programs hold the lock: `cat`, which has taken the stand-in's place."""
    held = 0
    for folder in Path("/proc").iterdir():
        try:
            held += folder.name.isdigit() and (folder / "cmdline").read_bytes() == b"cat\0"
        except OSError:  # it ended just now
            continue
    return held


async def _until(holders: int, what: str, seconds: float = LONGEST_S) -> None:
    for _ in range(int(seconds * 10)):
        if _holders() == holders:
            return
        await asyncio.sleep(0.1)
    equal(_holders(), holders, what)


@job(
    "The computer stays awake while an agent works, not while it waits for the person, "
    "and an engine that was killed keeps nothing awake.",
    long=True,
)
async def awake_while_it_works(j: Job) -> None:
    j.program("systemd-inhibit", INHIBIT)
    ask = {"question": "Red?", "options": [{"label": "Yes"}, {"label": "No"}]}
    j.model.will(
        say("One. ", wait("while it works"), "Two."),
        call("ask_user", questions=[ask]),
        say("Red it is.", wait("when it is killed")),
    )
    window = await j.open_chat()
    equal(_holders(), 0, "what keeps the computer awake before there is work")
    await window.write("Count to two.")
    await window.sees("One. ")
    await _until(1, "what keeps the computer awake while the model answers", 10)
    asked = (j.home / "asked-to-stay-awake").read_text()
    true("--what=idle " in asked and "sleep" not in asked, f"the lock that was asked for: {asked}")
    j.model.go_on("while it works")
    await window.end()
    await _until(0, "what keeps the computer awake after the turn")

    await window.write("Which colour?")
    await window.until(lambda: window.all("question_request"), "the question")
    await _until(0, "what keeps the computer awake while the person is asked")
    await window.choose("Yes")
    await window.sees("Red it is.")
    await _until(1, "what keeps the computer awake after the person's answer", 10)
    os.kill(j.engine.runs[-1]["pid"], signal.SIGKILL)
    await j.engine.ended()
    await _until(0, "what keeps the computer awake after the engine was killed", 5)
