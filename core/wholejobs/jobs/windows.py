"""Several windows at once: what each of them sees of the others and of the chats."""

import asyncio
import contextlib
import json
from collections.abc import Callable
from typing import Any

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from wholejobs import Job, JobFailed, Message, Way, call, equal, job, say, true, wait

QUESTION = {"question": "Which name?", "options": [{"label": "red"}, {"label": "blue"}]}
Fits = Callable[[Message], bool]


@job("Two windows on one chat show the same, and either may answer a question or press Stop.")
async def two_windows_on_one_chat(j: Job) -> None:
    j.model.will(
        call("ask_user", questions=[QUESTION], asked="Paint it"),
        say("It is blue.", asked="blue"),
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
    await first.end()
    await second.end()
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


@job("A window that stops reading holds up nobody; when it reads again it has every message.")
async def window_that_stops_reading(j: Job) -> None:
    pieces = [f"{i} " + "z" * 50_000 for i in range(80)]
    j.model.will(say(*pieces))
    window = await j.open_chat()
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
    # Every 15 seconds each window hears that its line is still there.
    await window.until(lambda: window.all("ping") or None, "ping")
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


@job(
    "What one window changes in the list of chats the other windows show without being asked.",
    known_fault={
        "the other window is not told of: a new name, a star, a chat filed away, a pinned folder, "
        "a new chat, a chat thrown away.": "Only the window that made the change gets the new "
        "list, so another one shows an old name, a chat that is gone, or none for a new one, until "
        "it asks. Seen for all six changes in every run."
    },
)
async def change_in_the_list_reaches_all_windows(j: Job) -> None:
    j.model.will(say("Hello."))
    first = await j.open_chat()
    await first.say("Hello.")
    second = await j.window()
    await second.show(first.chat)
    here: dict[str, Any] = {"session_id": first.chat}
    pin: dict[str, Any] = {"path": str(j.work), "pinned": True}
    changes: tuple[tuple[str, str, dict[str, Any], str, Fits], ...] = (
        ("a new name", "rename_session", {**here, "title": "Garden"}, "session_list",
         lambda m: bool(m["sessions"][0]["title"] == "Garden")),
        ("a star", "set_session_star", here, "session_list",
         lambda m: bool(m["sessions"][0]["starred"])),
        ("a chat filed away", "archive_session", here, "session_list",
         lambda m: bool(m["sessions"][0]["archived"])),
        ("a pinned folder", "set_workspace_pin", pin, "setup_state",
         lambda m: bool(m["pinned_workspaces"] == [str(j.work)])),
        ("a new chat", "new_session", here, "session_list",
         lambda m: len(m["sessions"]) == 2),
        ("a chat thrown away", "delete_session", here, "session_list",
         lambda m: first.chat not in str(m)),
    )  # fmt: skip
    missed = []
    for what, kind, fields, answer, told in changes:
        if kind == "new_session":
            await first.ask(
                kind, "session_state", lambda m: m["session_id"] != first.chat, **fields
            )
            kind, fields = "list_sessions", {}
        if not told(await first.ask(kind, answer, **fields)):
            await first.wait(answer, fits=told)  # the window that did it sees it in any case
        try:
            await second.wait(answer, fits=told, seconds=1)
        except JobFailed:
            missed.append(what)
    # The one that shows the deleted chat hears that it has ended, and can write nothing in it.
    await second.wait("session_state", state="cancelled")
    await second.write("Is anybody here?")
    refused = await second.wait("error")
    equal(refused["code"], "session_not_found", "writing in the deleted chat")
    true(not missed, f"the other window is not told of: {', '.join(missed)}.")
