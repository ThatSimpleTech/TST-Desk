"""The engine ends in the middle of a turn: it goes on by itself, and does no work twice."""

import asyncio

from wholejobs import WOKEN, Job, Window, call, equal, holds, job, say, todo, true, wait

#: Each run of it leaves a line, so that a second one would be seen.
MAKE = "echo run >> runs.txt; echo half > half.txt; sleep 60; echo x > done.txt"


async def _there(j: Job, name: str) -> None:
    """Until the project has this file."""
    async with asyncio.timeout(60):
        while True:
            if name in j.files():
                return
            await asyncio.sleep(0.05)


async def _comes_back(j: Job, window: Window) -> None:
    await j.start()
    await window.come_back()


def _lines(window: Window) -> int:
    """How often the chat says that the agent goes on."""
    return len({m["seq"] for m in window.all("turn_resumed")})


@job(
    "Killed while a command runs, the agent reads that it was cut, and it is not run twice.",
    may_swap=WOKEN,
)
async def killed_in_a_command(j: Job) -> None:
    j.model.will(
        todo(("Step", "in_progress"), goal="done.txt exists"),
        call("shell", command=MAKE),
        call("fs_write", path="done.txt", content="x\n", asked="Not finished: TST Desk restarted"),
        say("It is there.", wait("the end")),
    )
    window = await j.open_chat()
    await window.write("Make done.txt.")
    await window.approve()
    await _there(j, "half.txt")
    await j.saved()
    await j.engine.kill()
    await _comes_back(j, window)
    cut = await window.wait("tool_result", status="error")
    equal(cut["error_code"], "cut_by_restart", "what the chat says of the cut command")
    await window.sees("It is there.")
    equal(j.read("done.txt"), "x\n", "the work, with nobody there")
    equal(j.read("runs.txt"), "run\n", "how often the command ran")
    equal(_lines(window), 1, "the lines that say it goes on")


@job(
    "A card that was open at a hard stop is there again, and a yes to it lets the work go on.",
    may_swap=WOKEN,
)
async def killed_with_a_card_open(j: Job) -> None:
    j.model.will(
        todo(("Step", "in_progress"), goal="done.txt exists"),
        call("shell", command="echo x >> done.txt"),
        say("It is there.", wait("the end")),
    )
    window = await j.open_chat()
    await window.write("Make done.txt.")
    first = await window.wait("approval_request")
    for _ in range(3):
        # Each time the person looks again before answering. A card is no crash of the step.
        await j.saved()
        await j.engine.kill()
        await _comes_back(j, window)
        again = await window.wait("approval_request")
        equal(again["tool_call_id"], first["tool_call_id"], "the same card")
        equal(len(j.model.calls), 2, "the model calls so far")
        true("done.txt" not in j.files(), "the command ran without a yes")
    await window.approve(again)
    await window.sees("It is there.")
    equal(j.read("done.txt"), "x\n", "how often the command ran")


@job(
    "A question that was open when the app was quit is asked again, and the answer reaches the "
    "agent.",
    may_swap=WOKEN,
)
async def quit_with_a_question_open(j: Job) -> None:
    options = [{"label": "Red"}, {"label": "Blue"}]
    colour = {"question": "Which colour?", "header": "Colour", "options": options}
    j.model.will(
        call("ask_user", questions=[colour]),
        say("Blue it is.", asked="Blue"),
    )
    window = await j.open_chat()
    await window.write("Paint the shed.")
    first = await window.wait("question_request")
    await j.saved()
    await j.engine.end()
    await _comes_back(j, window)
    again = await window.choose("Blue")
    equal(again["tool_call_id"], first["tool_call_id"], "the same question")
    equal((await window.end())["failed"], False, "how the turn ended")
    equal(window.answer(), "Blue it is.", "the answer")


@job(
    "The app is quit in the middle of an answer and opened again: the answer comes, whole.",
    may_swap=WOKEN,
)
async def quit_in_an_answer(j: Job) -> None:
    j.put("a.txt", "the word is plum\n")
    j.model.will(
        call("fs_read", path="a.txt"),
        say("The word ", wait("never"), "is lost."),
        say("The word is plum.", asked="plum"),
    )
    window = await j.open_chat()
    await window.write("Which word is in a.txt?")
    await window.sees("The word ")
    await j.saved("The word ")
    await j.engine.end()
    await _comes_back(j, window)
    equal((await window.end())["failed"], False, "how the turn ended")
    equal(window.answer(), "The word is plum.", "the answer, with nothing twice")
    equal(_lines(window), 1, "the lines that say it goes on")


@job("What the person stopped stays stopped over a hard stop right after it.", may_swap=WOKEN)
async def stopped_stays_stopped(j: Job) -> None:
    j.model.will(
        say("One. ", wait("never"), "Two."),
        say("Here.", asked="Are you there?"),
    )
    window = await j.open_chat()
    await window.write("Count to two.")
    await window.sees("One. ")
    await window.stop()
    equal((await window.end())["error_code"], "stopped", "how the turn ended")
    await j.engine.kill()
    await j.start_again(window)
    await window.show(window.chat)
    equal(len(j.model.calls), 1, "the model calls after a restart")
    equal(_lines(window), 0, "the lines that say it goes on")
    await window.say("Are you there?")
    equal(window.answer(), "Here.", "the next answer")


@job(
    "After a second hard stop at the same step the turn waits for the person, and Resume goes on.",
    may_swap=WOKEN,
)
async def a_second_crash_waits(j: Job) -> None:
    j.model.will(
        say("One. ", wait("the first")),
        say("One and ", wait("the second"), asked="Count to two."),
        say("One, two.", asked="Count to two."),
    )
    window = await j.open_chat()
    await window.write("Count to two.")
    for told in ("One. ", "One and "):
        await window.sees(told)
        await j.saved(told)
        await j.engine.kill()
        await _comes_back(j, window)
    paused = await window.wait("session_state", state="paused")
    holds(paused["reason"], "TST Desk crashed twice at the same step", "why it waits")
    await j.saved()
    equal(len(j.model.calls), 2, "the model calls while it waits")
    await window.send("resume", session_id=window.chat)
    equal((await window.end())["failed"], False, "how the turn ended")
    equal(window.answer(), "One, two.", "the answer")
