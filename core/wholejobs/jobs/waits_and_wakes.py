"""A command outlives its time limit: the agent waits for it, and its end wakes the agent. It
waits for a time and for a file too."""

import asyncio
import json
import os
import re
import signal
from typing import Any

from wholejobs import (
    WOKEN,
    Answer,
    Job,
    JobFailed,
    Window,
    call,
    equal,
    holds,
    job,
    say,
    todo,
    true,
    wait,
)

#: Runs until there is a file called go, and says first which process it is.
BUILD = "echo pid $$; while [ ! -e go ]; do sleep 0.1; done; echo built; [ -e none ]"
#: What each job begins with: the time limit is over long before the command is.
MOVED = "still running after 1s"
LOOK, RUNS = "Look at the build", "The build is running."
SALES = "inbox/sales.csv"


def _build() -> Answer:
    return call("shell", command=BUILD, timeout_secs=1)


def _wait() -> Answer:
    return call("wait_for", job_id="job-1", why="The build has to finish.", asked=MOVED)


def _runs(window: Window) -> bool:
    """Whether the command goes on that said in this chat which process it is."""
    said = "".join(m.get("chunk") or m.get("output") or "" for m in window.of_chat())
    found = re.search(r"pid (\d+)", said)
    if found is None:
        raise JobFailed("the chat does not say which process the command is")
    try:
        os.kill(int(found[1]), 0)
    except ProcessLookupError:
        return False
    return True


async def _is_over(window: Window) -> None:
    async with asyncio.timeout(20):
        while True:
            if not _runs(window):
                return
            await asyncio.sleep(0.05)


async def _waits(window: Window) -> dict[str, object]:
    """Until the chat says that the agent waits; what it waits for."""
    waiting = await window.wait("turn_wait", fits=lambda m: m["waiting"] is not None)
    return dict(waiting["waiting"])


def _woken(window: Window) -> list[object]:
    """What woke the agent, each time."""
    return [m["woken_by"] for m in window.all("turn_wait") if m["waiting"] is None]


@job("A command that outlives its time limit goes on, and the agent waits for its end.")
async def outlives_its_time(j: Job) -> None:
    j.model.will(_build(), _wait(), say("The build failed.", asked="exited with code 1"))
    window = await j.open_chat()
    await window.write("Build it.")
    await window.approve()
    waits = await _waits(window)
    equal(waits["job_id"], "job-1", "what the chat says it waits for")
    equal(waits["why"], "The build has to finish.", "the agent's word for it")
    await asyncio.sleep(1)
    equal(len(j.model.calls), 2, "the model calls while it waits")
    true(_runs(window), "the command ended with its time limit")
    j.put("go", "")
    equal((await window.end())["failed"], False, "how the turn ended")
    equal(window.answer(), "The build failed.", "the answer")
    equal(_woken(window), ["job"], "what woke the agent")
    equal(len(window.all("user_turn")), 1, "the turns")


async def _cut_while_it_waits(j: Job, *, killed: bool) -> None:
    j.model.will(_build(), _wait(), say("I have to build it again.", asked="restarted while"))
    window = await j.open_chat()
    await window.write("Build it.")
    await window.approve()
    await _waits(window)
    await j.saved()
    if killed:
        await j.engine.kill(alone=True)
        true(_runs(window), "the command went with the engine, so this shows nothing")
    else:
        await j.engine.end()
        await _is_over(window)
    await j.start()
    await window.come_back()
    await window.sees("I have to build it again.")
    await _is_over(window)
    equal([job["status"] for job in window.all("shell_jobs")[-1]["jobs"]], ["lost"], "the list")


@job(
    "Killed while the agent waits for a command, TST Desk ends what is left of the command, and "
    "the agent reads that it is gone.",
    may_swap=WOKEN,
)
async def killed_while_it_waits(j: Job) -> None:
    await _cut_while_it_waits(j, killed=True)


@job(
    "Quit while the agent waits for a command, TST Desk ends the command with it, and once it is "
    "open again the agent reads that at once.",
    may_swap=WOKEN,
)
async def quit_while_it_waits(j: Job) -> None:
    await _cut_while_it_waits(j, killed=False)


@job(
    "The app is quit and opened again while the agent waits for a time: it waits until the same "
    "time, with no call to the model.",
    may_swap=WOKEN,
)
async def quit_while_it_waits_for_a_time(j: Job) -> None:
    j.model.will(
        call("wait_for", minutes=0.2, why="The other computer is copying."),
        say("The time is over.", asked="The time is up"),
    )
    window = await j.open_chat()
    await window.write("Look again in a moment.")
    before = await _waits(window)
    await j.saved()
    await j.engine.end()
    await j.start()
    await window.come_back()
    equal((await _waits(window))["until"], before["until"], "until when, after the restart")
    equal(len(j.model.calls), 1, "the model calls while it waits")
    await window.end()
    equal(window.answer(), "The time is over.", "the answer")


def _reads_the_sales(j: Job) -> None:
    """The agent waits for the file of a colleague, reads it, and answers."""
    j.model.will(
        call("wait_for", file=SALES),
        call("fs_read", path=SALES, asked=f"{SALES} is there now."),
        say("They come to 15.", asked="row 5"),
    )


@job(
    "The agent waits for a colleague's file, in a folder that is not there yet. It comes in "
    "pieces, and the agent goes on once it is whole."
)
async def waits_for_a_file(j: Job) -> None:
    _reads_the_sales(j)
    window = await j.open_chat()
    await window.write("Add up the sales when they are there.")
    waits = await _waits(window)
    equal((waits["file"], waits["why"]), (SALES, ""), "what the chat says it waits for")
    await asyncio.sleep(3)
    for rows in range(1, 6):
        j.put(SALES, "".join(f"row {row}\n" for row in range(1, rows + 1)))
        await asyncio.sleep(1)
    equal(len(j.model.calls), 1, "the model calls while the file is written")
    equal((await window.end())["failed"], False, "how the turn ended")
    equal(window.answer(), "They come to 15.", "the answer")
    equal(_woken(window), ["file"], "what woke the agent")


@job(
    "The app is quit while the agent waits for a file, and the file comes meanwhile: once the app "
    "is open again the agent goes on with it.",
    may_swap=WOKEN,
)
async def a_file_comes_while_it_is_quit(j: Job) -> None:
    _reads_the_sales(j)
    window = await j.open_chat()
    await window.write("Add up the sales when they are there.")
    await _waits(window)
    await j.saved()
    await j.engine.end()
    j.put(SALES, "".join(f"row {row}\n" for row in range(1, 6)))
    await j.start()
    await window.come_back()
    await window.sees("They come to 15.")
    equal(_woken(window)[-1], "file", "what woke the agent")


@job(
    "The computer sleeps while the agent waits for a file that comes meanwhile. The agent goes on "
    "with it once the computer is awake."
)
async def the_computer_sleeps_while_it_waits(j: Job) -> None:
    _reads_the_sales(j)
    window = await j.open_chat()
    await window.write("Add up the sales when they are there.")
    await _waits(window)
    pid = json.loads((j.data / "port.json").read_text())["pid"]
    os.kill(pid, signal.SIGSTOP)
    j.put(SALES, "".join(f"row {row}\n" for row in range(1, 6)))
    await asyncio.sleep(8)
    equal(_woken(window), [], "what woke the agent while the computer slept")
    os.kill(pid, signal.SIGCONT)
    equal((await window.end())["failed"], False, "how the turn ended")
    equal(window.answer(), "They come to 15.", "the answer")
    equal(_woken(window), ["file"], "what woke the agent")


RELEASE, TOTAL = "Write release.md while the build runs", "Write sales.md"
BESIDE = "sh build.sh"
CHECK = "sh check.sh"


async def _approving(window: Window) -> dict[str, object]:
    """The person approves what the agent asks for, until it waits; what it waits for."""
    while True:
        message = await window.wait("approval_request", "turn_wait")
        if message["type"] == "approval_request":
            await window.approve(message)
        elif message["waiting"] is not None:
            return dict(message["waiting"])


async def _builds_beside(
    j: Job, *, code: int = 0, read: bool = True, quit_after: bool = False
) -> Any:
    """A page is written while a build runs, then one with the sales of a colleague. The build
    ends with *code* while the agent waits, for both or, when it does not *read* how the build
    went, for the sales alone. How the turn ended."""
    waits_for_both = (
        call("wait_for", job_id="job-1", file=SALES, why="The build has to finish."),
        call("wait_for", file=SALES, asked=f"job-1: exited with code {code}"),
    )
    j.put("build.sh", f"until [ -e go ]; do sleep 0.1; done\necho built\nexit {code}\n")
    j.put("check.sh", "test -s release.md && grep -q 15 sales.md\n")
    j.model.will(
        todo((RELEASE, "in_progress"), (TOTAL, "pending"), goal="Both pages are there"),
        call("shell", command=BESIDE, background=True),
        call("fs_write", path="release.md", content="Faster\n", asked="background job job-1"),
        *(waits_for_both if read else [call("wait_for", file=SALES)]),
        call("fs_read", path=SALES, asked=f"{SALES} is there now."),
        call("fs_write", path="sales.md", content="15\n", asked="row 5"),
        call("shell", command=CHECK),
        todo((RELEASE, "done", "it is there"), (TOTAL, "done", "check.sh passed")),
        say("Yes, check.sh passed.\n\nBoth pages are there.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: met", asked="exit code: 0"),
    )
    if code:
        j.model.will(say("Goal: met", asked=f"`{BESIDE}`: exited with code {code}"))
    window = await j.open_chat()
    await window.write("Build it, and write both pages. The sales come from my colleague.")
    waits = await _approving(window)
    if read:
        equal((waits["job_id"], waits["file"]), ("job-1", SALES), "what it waits for first")
        j.put("go", "")
        waits = await _approving(window)
    equal((waits["job_id"], waits["file"]), (None, SALES), "what it waits for then")
    if not read:
        j.put("go", "")
        await window.wait("shell_jobs", fits=lambda m: m["jobs"][0]["status"] == "exited")
    if quit_after:
        await j.saved()
        await j.engine.end()
        await j.start()
        await window.come_back()
    j.put(SALES, "".join(f"row {row}\n" for row in range(1, 6)))
    return await window.end(approving=True)


@job(
    "A build ends well while the agent waits for it and for a file, and pages are written before "
    "and after that: the job is done, and nothing is said to be open."
)
async def a_build_beside_the_work(j: Job) -> None:
    end = await _builds_beside(j)
    equal((end["card"]["state"], end["needs"]), ("done", []), "how the turn ended")


@job("The same when the agent waits for the file alone and never reads how the build went.")
async def a_build_that_nobody_reads(j: Job) -> None:
    end = await _builds_beside(j, read=False)
    equal((end["card"]["state"], end["needs"]), ("done", []), "how the turn ended")


@job("The same with the app quit once the build has ended.", may_swap=WOKEN)
async def a_build_beside_the_work_and_a_restart(j: Job) -> None:
    end = await _builds_beside(j, quit_after=True)
    equal((end["card"]["state"], end["needs"]), ("done", []), "how the turn ended")


@job("A build that fails beside the work is named with its exit code, whatever passed since.")
async def a_build_that_fails_beside_the_work(j: Job) -> None:
    end = await _builds_beside(j, code=1)
    left = [{"kind": "unsettled", "text": BESIDE, "reason": "exited with code 1"}]
    equal((end["card"]["state"], end["needs"]), ("not_finished", left), "how the turn ended")


@job("Stop while the agent waits ends the turn and the command, and nothing wakes the chat.")
async def stop_while_it_waits(j: Job) -> None:
    j.model.will(_build(), _wait(), say("You stopped it.", asked="What happened?"))
    window = await j.open_chat()
    await window.write("Build it.")
    await window.approve()
    await _waits(window)
    await window.stop()
    equal((await window.end())["error_code"], "stopped", "how the turn ended")
    await _is_over(window)
    await asyncio.sleep(1)
    equal(len(window.all("user_turn")), 1, "the turns with nobody there")
    await window.say("What happened?")
    equal(window.answer(), "You stopped it.", "the next answer")


@job("What the person writes ends the wait at once, and Go on now does too: the command runs on.")
async def the_person_ends_the_wait(j: Job) -> None:
    j.model.will(
        _build(),
        _wait(),
        call("wait_for", job_id="job-1", why="The build is nearly done.", asked="Is it far?"),
        say("I went on without it.", asked="pressed Go on now"),
        say("Goal: met", asked="Goal: met"),
        say("It failed.", asked="exited with code 1"),
    )
    window = await j.open_chat()
    await window.write("Build it.")
    await window.approve()
    await _waits(window)
    await window.write("Is it far?", steer=True)
    await _waits(window)
    await window.send("end_wait", session_id=window.chat)
    await window.end()
    equal(_woken(window), ["message", "go_on"], "what woke the agent")
    equal(window.answer(), "I went on without it.", "the answer")
    true(_runs(window), "Go on now ended the command")
    j.put("go", "")
    await window.end()
    equal(window.answer(), "It failed.", "the answer once it had ended")


@job("A command ends while the person writes: both reach the agent, each of them once.")
async def ends_while_the_person_writes(j: Job) -> None:
    j.model.will(
        _build(),
        say("It is building.", asked=MOVED),
        say("The build failed.", wait("the message is there"), asked="exited with code 1"),
        say("The logo is blue.", asked="Make the logo blue."),
    )
    window = await j.open_chat()
    await window.write("Build it.")
    await window.approve()
    await window.end()
    # The box still has "Make the logo" in it when the command ends and the agent goes on.
    j.put("go", "")
    woken = await window.wait("user_turn", fits=lambda m: m.get("from_app") is True)
    holds(woken["content"], "has ended with exit code 1.", "what the chat says began the turn")
    await window.write("Make the logo blue.")
    await window.wait("user_message_accepted")
    j.model.go_on("the message is there")
    await window.end()
    if not any(m["content"] == "Make the logo blue." for m in window.all("user_turn")):
        await window.end()
    await window.sees("The logo is blue.")
    news = [r for r in j.model.calls if "exited with code 1" in r.text]
    equal(news[-1].text.count("job-1: exited with code 1"), 1, "how often the agent reads of it")


@job("A turn ends while a build runs: its card says that, and the build's end wakes the agent.")
async def ends_waiting(j: Job) -> None:
    async def row() -> tuple[object, ...]:
        listed = await window.ask("list_sessions", "session_list")
        chat = next(one for one in listed["sessions"] if one["session_id"] == window.chat)
        return chat["card"], chat["attention"], chat["busy"]

    step = {"content": LOOK, "status": "blocked", "note": "it still runs"}
    goal = {"request": "Build it", "quality": "It is built", "check": "Look"}
    j.model.will(
        _build(),
        call("task_list", tasks=[{**step, "waits_for": RUNS}], goal=goal, asked=MOVED),
        say("I look at it once it is built."),
        say(f"Goal: waiting, {RUNS}", asked="of these lines"),
    )
    window = await j.open_chat()
    end = await window.say("Build it.", approving=True)
    card = {"state": "waiting", "line": RUNS, "more": 0, "wakes": True}
    equal(end["card"], card, "the card")
    equal(await row(), ("waiting", None, True), "the chat in the list")
    j.model.will(
        todo((LOOK, "done", "it failed"), asked="exited with code 1"),
        say("The build failed."),
        say("Yes, I read how it ended.", asked="You marked"),
        say("Goal: met", asked="of these lines"),
        say("Goal: met", asked="This review round ran no checks"),
    )
    j.put("go", "")
    await window.sees("The build failed.")
    end = await window.end()
    equal(end["card"]["wakes"], False, "whether something more is to come")
    woke = [m["content"] for m in window.all("user_turn") if m.get("from_app")]
    equal(len(woke), 1, "turns that the app began")


@job("A command that ends while the person's next message is being answered is told in that turn.")
async def ends_in_the_next_turn(j: Job) -> None:
    j.model.will(
        _build(),
        say("It is building.", asked=MOVED),
        say("It is blue now.", wait("the end of the build"), asked="Make the logo blue."),
        say("And the build failed.", asked="exited with code 1"),
    )
    window = await j.open_chat()
    await window.write("Build it.")
    await window.approve()
    await window.end()
    await window.write("Make the logo blue.")
    await window.wait("user_turn", fits=lambda m: m["content"] == "Make the logo blue.")
    j.put("go", "")
    await window.wait("shell_jobs", fits=lambda m: m["jobs"][0]["status"] == "exited")
    j.model.go_on("the end of the build")
    await window.sees("And the build failed.")
    equal([m for m in window.all("user_turn") if m.get("from_app")], [], "turns of the app's own")


@job("A scheduled run starts a server, tries it, and leaves nothing running.", long=True)
async def a_scheduled_run_leaves_nothing(j: Job) -> None:
    j.model.will(
        call("shell", command="echo pid $$; echo up; sleep 300", background=True),
        call("shell_job_output", job_id="job-1", wait_secs=5, asked="job-1"),
        say("The server starts.", asked="up"),
    )
    window = await j.open_chat()
    await window.ask(
        "save_job",
        "job_list",
        instruction="See whether the server starts.",
        workspace=str(j.work),
        next_run="2026-01-05T09:00:00+00:00",
        deliver_to="window",
    )
    done = await window.wait("job_list", fits=lambda m: bool(m["jobs"][0]["last_status"]))
    await window.show(done["jobs"][0]["last_session_id"])
    await window.end(approving=True)
    await _is_over(window)
