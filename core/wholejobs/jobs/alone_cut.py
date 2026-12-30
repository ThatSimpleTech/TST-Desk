"""A run that was left alone when the engine died: it goes on with nobody there, or says why not."""

import asyncio
import json
from typing import Any

from wholejobs import (
    WOKEN,
    Job,
    Message,
    Window,
    call,
    equal,
    holds,
    job,
    say,
    todo,
    together,
    true,
    wait,
)
from wholejobs.jobs.alone import PODMAN, judged

MET = "definition of done met"
#: Each run of it leaves a line, so that a second one would be seen.
SEND = "echo sent >> letters.txt; echo half > half.txt; sleep 60; echo sent > done.txt"


async def _signed(
    j: Job, objective: str, done: str, *, podman: str = PODMAN, **caps: Any
) -> Window:
    """Sign a charter; the window shows the run, and the model has not answered it yet."""
    j.program("podman", podman)
    j.put("todo.txt", f"{objective}\n")
    j.repository()
    window = await j.open_chat()
    charter = {"objective": objective, "definition_of_done": [done], "boundary": {}, "caps": caps}
    began = await window.ask(
        "start_autonomy", "autonomy_start", workspace_path=str(j.work), charter=charter
    )
    equal((began["ready"], began["error"]), (True, None), "whether the run began")
    await j.model.waits("the window shows the run")
    await window.show(began["session_id"])
    await window.ask("list_sessions", "session_list")
    j.model.go_on("the window shows the run")
    return window


async def _there(j: Job, name: str) -> None:
    """Until the project has this file."""
    async with asyncio.timeout(60):
        while name not in j.files():  # noqa: ASYNC110 - files tell nobody
            await asyncio.sleep(0.05)


async def _killed(j: Job, window: Window, text: str = "", *, alone: bool = False) -> None:
    """The engine dies once all is on disk, and nobody opens the chat after its next start.
    With *alone* what it started runs on, as after a crash."""
    await j.saved(text)
    await j.engine.kill(alone=alone)
    await j.engine.start()
    await window.connect()
    await window.greet()


async def _summary(j: Job, window: Window) -> Message:
    """What the person finds in the chat once the run has stopped."""
    run = window.chat
    async with asyncio.timeout(90):
        while True:
            rows = (await window.ask("list_sessions", "session_list"))["sessions"]
            state = next(row["state"] for row in rows if row["session_id"] == run)
            if state == "complete":
                break
            await asyncio.sleep(0.1)
    await window.show(run)
    card = await window.wait("autonomy_summary")
    equal(len({m["seq"] for m in window.all("autonomy_summary")}), 1, "how often it says so")
    equal(window.all("approval_request"), [], "what somebody was asked for")
    return card


def _lines(window: Window) -> int:
    """How often the chat says that the agent goes on."""
    return len({m["seq"] for m in window.all("turn_resumed")})


@job(
    "Killed in the middle of an answer, a run left alone asks for it again and reaches its goal "
    "with nobody there.",
    may_swap=WOKEN,
)
async def alone_cut_in_an_answer(j: Job) -> None:
    j.model.when(judged, say("GREEN", asked=["Item: a.txt exists", "a.txt is there."]))
    j.model.will(
        together(
            say(wait("the window shows the run")), call("fs_write", path="a.txt", content="a\n")
        ),
        say("Now a.txt ", wait("never"), "is lost."),
        say("a.txt is there.", asked="wrote 2 bytes"),
        say("Goal: met", asked="Goal: met"),
    )
    window = await _signed(j, "Write a.txt", "a.txt exists")
    await window.sees("Now a.txt ")
    await _killed(j, window, "Now a.txt ")
    card = await _summary(j, window)
    equal((card["reason"], card["changed"]), (MET, ["a.txt"]), "its end")
    equal((window.answer(), _lines(window)), ("a.txt is there.", 1), "the chat")


@job(
    "Killed while a command of a run left alone does something, the command is not run again: the "
    "agent reads that it was cut, looks, and goes on.",
    may_swap=WOKEN,
)
async def alone_cut_in_an_action(j: Job) -> None:
    j.model.when(judged, say("GREEN", asked=["Item: the letter is sent", "It is sent."]))
    j.model.will(
        together(say(wait("the window shows the run")), call("shell", command=SEND)),
        call("shell", command="cat letters.txt", asked="Not finished: TST Desk restarted"),
        say("It is sent.", asked="sent"),
        say("Goal: met", asked="Goal: met"),
    )
    window = await _signed(j, "Send the letter", "the letter is sent")
    await _there(j, "half.txt")
    await _killed(j, window)
    card = await _summary(j, window)
    equal(card["reason"], MET, "its end")
    equal(j.read("letters.txt"), "sent\n", "how often the letter was sent")
    ran = [json.loads(line)[-1] for line in (j.home / "podman.txt").read_text().splitlines()]
    equal(ran, [SEND, "cat letters.txt"], "what ran in the container")
    cut = [m for m in window.all("tool_result") if m["error_code"] == "cut_by_restart"]
    equal(len({m["seq"] for m in cut}), 1, "the calls that the chat says were cut")


@job(
    "Killed while a run left alone checks its goal between two turns, it checks again, goes on to "
    "the next turn, and has lost none of what it counts.",
    may_swap=WOKEN,
)
async def alone_cut_between_two_turns(j: Job) -> None:
    j.model.when(
        judged,
        say(wait("never"), "RED"),
        say("RED", asked="Item: both files exist"),
        say("GREEN", asked="b.txt is there too."),
    )
    j.model.will(
        together(
            say(wait("the window shows the run")), call("fs_write", path="a.txt", content="a\n")
        ),
        say("a.txt is there."),
        say("Goal: met", asked="Goal: met"),
        call(
            "fs_write",
            path="b.txt",
            content="b\n",
            asked="Finished 1 turn, 3 of 50 model calls used",
        ),
        say("b.txt is there too."),
        say("Goal: met", asked="Goal: met"),
    )
    window = await _signed(j, "Write a.txt and b.txt", "both files exist", max_iterations=50)
    await window.wait("turn_complete")
    await j.model.waits("never")
    await _killed(j, window)
    card = await _summary(j, window)
    equal((card["reason"], card["changed"]), (MET, ["a.txt", "b.txt"]), "its end")
    equal(_lines(window), 0, "the lines that say a cut turn goes on")


@job(
    "A run left alone that the person stopped does not go on after a hard stop.",
    may_swap=WOKEN,
)
async def alone_and_stopped(j: Job) -> None:
    j.model.will(say(wait("the window shows the run"), "One. ", wait("never"), "Two."))
    window = await _signed(j, "Count to two", "it is counted")
    await window.sees("One. ")
    await window.stop()
    equal((await window.end())["error_code"], "stopped", "how the turn ended")
    await _killed(j, window)
    await window.show(window.chat)
    await j.saved()
    equal(len(j.model.calls), 1, "the model calls after the restart")
    equal((window.all("autonomy_summary"), _lines(window)), ([], 0), "what the chat says")


@job(
    "A run left alone whose container program is gone after a hard stop ends, and says why.",
    may_swap=WOKEN,
)
async def alone_without_its_container(j: Job) -> None:
    j.model.will(say(wait("the window shows the run"), "One. ", wait("never"), "Two."))
    window = await _signed(j, "Count to two", "it is counted")
    await window.sees("One. ")
    await j.saved("One. ")
    await j.engine.kill()
    j.program("podman", "#!/bin/sh\nexit 1\n")
    await j.engine.start()
    await window.come_back()
    card = await window.wait("autonomy_summary")
    holds(card["reason"], "TST Desk stopped in the middle of it, and it can't go on", "why")
    ended = [m for m in window.all("turn_complete") if m["error_code"] == "interrupted_by_restart"]
    equal(len({m["seq"] for m in ended}), 1, "the turn that was cut is closed")
    equal(len(j.model.calls), 1, "the model calls after the restart")


@job(
    "After a second hard stop at the same step a run left alone waits for the person, and goes "
    "on once they say so.",
    may_swap=WOKEN,
)
async def alone_after_two_crashes(j: Job) -> None:
    j.model.when(judged, say("GREEN", asked=["Item: it is counted", "One, two."]))
    j.model.will(
        say(wait("the window shows the run"), "One. ", wait("the first")),
        say("One and ", wait("the second")),
        say("One, two."),
    )
    window = await _signed(j, "Count to two", "it is counted")
    for told in ("One. ", "One and "):
        await window.sees(told)
        await j.saved(told)
        await j.engine.kill()
        await j.engine.start()
        await window.come_back()
    paused = await window.wait("session_state", state="paused")
    holds(paused["reason"], "TST Desk crashed twice at the same step", "why it waits")
    await j.saved()
    equal(len(j.model.calls), 2, "the model calls while it waits")
    await window.send("resume", session_id=window.chat)
    equal((await window.wait("autonomy_summary"))["reason"], MET, "its end")
    true("autonomy_summary" in {m["type"] for m in window.messages}, "it told its end")


@job(
    "Killed in review round 2, a run left alone resumes in round 2 without restarting the count "
    "and finishes cleanly.",
    may_swap=WOKEN,
)
async def alone_cut_in_round_two(j: Job) -> None:
    j.model.when(judged, say("GREEN", asked=["Item: a.txt is verified", "Refined a.txt."]))
    j.model.will(
        together(
            say(wait("the window shows the run")),
            todo(("Write a.txt", "in_progress"), ("Verify a.txt", "pending")),
        ),
        call("fs_write", path="a.txt", content="v1\n"),
        call("shell", command="test -s a.txt"),
        todo(("Write a.txt", "done", "written"), ("Verify a.txt", "done", "checked")),
        say("Yes, test passed.\n\na.txt is written.", asked="You marked"),
        call("fs_write", path="a.txt", content="v2\n", asked="Review round 1"),
        call("shell", command="test -s a.txt"),
        say("Refined a.txt."),
        say("Checking round two ", wait("never"), "lost.", asked="Review round 2"),
        call("shell", command="test -s a.txt", asked="Review round 2"),
        say("Goal: met"),
    )
    window = await _signed(j, "Write a.txt and verify it", "a.txt is verified")
    await window.wait("todo_loop", kind="review_started", round=2)
    await j.model.waits("never")
    await _killed(j, window)
    card = await _summary(j, window)
    equal((card["reason"], card["changed"]), (MET, ["a.txt"]), "its end")
    equal(_lines(window), 1, "resumed once")
    loops = window.all("todo_loop")
    started = sorted({(e["seq"], e["round"]) for e in loops if e["kind"] == "review_started"})
    equal([r for _, r in started], [1, 2], "review rounds kept across restart")
    clean = sorted({(e["seq"], e["round"]) for e in loops if e["kind"] == "review_clean"})
    equal([r for _, r in clean], [2], "ended clean in round 2")
