"""Several windows at once: what each of them sees of the others and of the chats."""

import asyncio
import contextlib
import json

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from wholejobs import (
    Job,
    JobFailed,
    Way,
    Window,
    call,
    equal,
    job,
    refuse,
    say,
    together,
    true,
    wait,
)

QUESTION = {"question": "Which name?", "options": [{"label": "red"}, {"label": "blue"}]}


@job("Two windows on one chat show the same, and either may answer a question or press Stop.")
async def two_windows_on_one_chat(j: Job) -> None:
    j.model.will(
        call("ask_user", questions=[QUESTION], asked="Paint it"),
        call("shell", command="uname", asked="blue"),
        say("It is blue.", asked="Linux"),
        say("One. ", wait("stop"), "Two."),
        say("Alone."),
        say("Both."),
    )
    first = await j.open_chat()
    second = await j.window()
    await second.show(first.chat)
    third = await j.window()
    await first.write("Paint it.")
    card = await first.wait("question_request")
    # A window that shows another chat, or none, is told by the list that somebody has to come.
    await third.wait("session_list", fits=lambda m: m["sessions"][0]["attention"] == "waiting")
    await second.choose("blue")
    await first.wait("question_answered", tool_call_id=card["tool_call_id"])
    # The same with leave for a command: a Yes here, and then a No from the other window.
    leave = await second.wait("approval_request")
    await first.approve(await first.wait("approval_request"))
    await first.end()
    await second.end()
    no = {"session_id": first.chat, "tool_call_id": leave["tool_call_id"]}
    refused = await second.ask("deny", "error", **no)
    equal(refused["code"], "no_pending_approval", "the answer to a No after the Yes")
    equal((first.answer(), second.answer()), ("It is blue.", "It is blue."), "both answers")
    # The first answer counts. The one who answers later is told so.
    late = {"tool_call_id": card["tool_call_id"], "answers": [{"selected": ["red"], "text": ""}]}
    await first.send("answer_question", session_id=first.chat, **late)
    equal((await first.wait("error"))["code"], "no_pending_question", "the answer to the late one")

    await first.write("Count to two.")
    await first.sees("One. ")
    await second.stop()
    for window in (first, second):
        equal((await window.end())["error_code"], "stopped", "how the turn ended")

    # A window that lets go of the chat hears no more of it; the chat goes on.
    await second.send("detach", session_id=first.chat)
    await second.ask("list_sessions", "session_list")
    before = len(second.of_chat(first.chat))
    await first.say("Go on without it.")
    await second.ask("list_sessions", "session_list")
    equal(len(second.of_chat(first.chat)), before, "what came after the window let go")
    await second.show(first.chat, second.last_seq() + 1)
    # Opened twice, the chat still comes once.
    await second.show(first.chat, second.last_seq() + 1)
    await first.say("Is anybody here?")
    await second.end()
    rows = first.of_chat(first.chat)
    numbers = [row["seq"] for row in second.of_chat(first.chat)]
    equal(numbers, list(range(1, len(numbers) + 1)), "the numbers of the second window's messages")
    equal(rows[1:], second.of_chat(first.chat), "the messages of both windows")

    # A switch turned in one window is turned in the others.
    await first.ask("set_skip_all_approvals", "setup_state", enabled=True)
    for window in (second, third):
        await window.wait("setup_state", skip_all_approvals=True)
    true(not third.of_chat(first.chat), "a window that shows no chat was sent one")


async def _hears_that_the_line_is_there(window: Window) -> None:
    """Three times a ping: the window takes a line that is silent for 30 seconds for a dead one."""

    def heard(times: int) -> bool | None:
        return len(window.all("ping")) >= times or None

    for times in (1, 2, 3):
        what = f"ping number {times}"
        await window.until(lambda n=times: heard(n), what, seconds=30, errors=False)  # type: ignore[misc]


@job(
    "A window that stops reading holds up nobody; when it reads again it has every message.",
    long=True,
)
async def window_that_stops_reading(j: Job) -> None:
    # First much at once, so that the line is full, and then many small ones: it stays behind by
    # more messages than anybody would keep ready for it.
    pieces = [f"{i} " + "z" * 50_000 for i in range(80)] + [f"{i}, " for i in range(1500)]
    j.model.will(say(*pieces))
    window = await j.open_chat()
    pings = asyncio.create_task(_hears_that_the_line_is_there(window))
    # Not compressed, so that what waits for it fills the line.
    slow = await j.line(Way(compressed=False))
    await slow.greet()
    await slow.show(window.chat)
    slow.hold()
    await window.write("Write very much.")
    end = await window.end()
    true(not slow.all("turn_complete"), "the slow window read all the same: too little was said")
    slow.read_on()
    equal((await slow.end())["seq"], end["seq"], "the end of the turn in the slow window")
    equal(slow.answer(), "".join(pieces), "the answer in the slow window")

    # What is sent to all windows does not wait for one that reads nothing. When too much has
    # gathered for it, it is cut off and told to come again. How much of it still came through
    # depends on the computer, so this line is none of the job's windows and not recorded.
    address = f"ws://127.0.0.1:{j.engine.port}"
    async with connect(address, compression=None, max_size=None, max_queue=1) as asleep:
        await asleep.send(json.dumps({"type": "hello", "token": j.engine.token, "version": 1}))
        await asleep.recv()
        await window.ask("set_workspace_pin", "setup_state", path="/" + "z" * 2**21, pinned=True)
        # The first 4 to 10 MB wait where the engine does not see them, in the kernel, so there has
        # to be much more than the engine lets wait itself.
        for i in range(20):
            on = i % 2 == 0
            await window.ask("set_skip_all_approvals", "setup_state", enabled=on)
        await window.ask("set_workspace_pin", "setup_state", path="/" + "z" * 2**21, pinned=False)
        with contextlib.suppress(ConnectionClosed, TimeoutError):
            async with asyncio.timeout(20):
                async for _ in asleep:
                    pass
        # 1013 is said to it; one that does not even hear that within a second is just cut off.
        true(asleep.close_code in (1013, 1006), "a window that reads nothing is never cut off")
    await pings
    # Nor does such a window hold up the end: the engine has five seconds for all of it, and gives
    # back something else than 0 when it needs more.
    async with connect(address, compression=None, max_size=None, max_queue=1) as asleep:
        await asleep.send(json.dumps({"type": "hello", "token": j.engine.token, "version": 1}))
        await asleep.recv()
        for on in (True, False):
            await window.ask("set_skip_all_approvals", "setup_state", enabled=on)
        await j.engine.end()
        with contextlib.suppress(ConnectionClosed):
            async for _ in asleep:
                pass
    for each in (window, slow):
        equal((await each.closed())[0], 1001, "how the line of a window that listens ended")


@job("How a chat ends that a window does not show, the window is told without its asking.")
async def end_of_a_chat_is_told(j: Job) -> None:
    j.model.will(
        refuse(401, "No such key."),
        together(say("I look. ", wait("it is told")), call("shell", command="uname")),
        refuse(401, "No such key.", asked="Linux"),
    )
    window = await j.open_chat()
    other = await j.window()
    lists = 0

    async def told(what: str, attention: str | None, ended: str | None) -> None:
        """Until a list that nobody asked for says this of the chat, after the ones before."""

        def says() -> int | None:
            for number, m in enumerate(other.all("session_list")[lists:], lists + 1):
                row = m["sessions"][0]
                if (row["attention"], row["ended"]) == (attention, ended):
                    return number
            return None

        nonlocal lists
        lists = await other.until(says, f"list in which the chat {what}", seconds=20)

    await window.write("Work.")
    await told("has failed", "failed", "failed")
    await window.write("Work on.")
    await told("works again", None, None)
    j.model.go_on("it is told")
    leave = await window.wait("approval_request")
    await told("waits for the person", "waiting", None)
    await window.approve(leave)
    await told("has failed again", "failed", "failed")


@job(
    "When the work in a chat is done, a window that does not show the chat sees that it is over.",
    known_fault={
        "the other window still shows the chat at work": "The list of chats is sent when a chat "
        "gets a mark, and work that ends well gives it none. The last list is from the middle of "
        "the work, so other windows show 'Working' until they ask or something else happens. In "
        "every run."
    },
)
async def end_of_the_work_is_told(j: Job) -> None:
    j.model.will(say("One. ", wait("the other window has heard of it"), "Two."))
    window = await j.open_chat()
    other = await j.window()
    await window.write("Count to two.")
    await window.sees("One. ")
    await other.until(lambda: _at_work(other) or None, "list in which the chat is at work")
    j.model.go_on("the other window has heard of it")
    await window.end()
    with contextlib.suppress(JobFailed):
        await other.until(lambda: not _at_work(other) or None, "list without it", seconds=10)
    true(not _at_work(other), "the other window still shows the chat at work")


def _at_work(window: Window) -> bool:
    """Whether the last list the window was sent has a chat that is at work."""
    return any(row["busy"] for row in window.all("session_list")[-1]["sessions"])
