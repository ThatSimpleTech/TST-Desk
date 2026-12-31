"""The reply is the result: what the agent tells the app of its goal is in no answer."""

import asyncio

from wholejobs import WOKEN, Job, Window, call, equal, holds, job, lacks, say, todo, wait

HOURS = "Put in the opening hours"
LOOK = "sh check.sh"
REPORT = "The hours are on the page: 9 to 18, Monday to Saturday."
NEW = "The hours are on the page: 9 to 18, Monday to Friday. Saturday was wrong."
CHECKED = "I compared the page with the request, and nothing is missing."
ASKED = "Put our opening hours on the page."


def _begins(j: Job) -> None:
    j.put("index.html", "<h1>Flowers</h1>\n")
    j.put("check.sh", "grep '9 to 18' index.html\n")
    j.model.will(
        todo((HOURS, "in_progress"), goal="The hours are on the page"),
        call("fs_write", path="index.html", content="<h1>Flowers</h1>\n<p>9 to 18</p>\n"),
        call("shell", command=LOOK),
        todo((HOURS, "done", "it is there")),
        say(f"Yes, check.sh passed.\n\n{REPORT}", asked="You marked"),
        call("shell", command=LOOK, asked=["Review round 1", 'write the line "New reply:"']),
    )


async def _asked_for(j: Job, answers: int) -> None:
    """Until the model has been asked so often."""
    async with asyncio.timeout(60):
        while True:
            if len(j.model.calls) >= answers:
                return
            await asyncio.sleep(0.05)


def _said_to_the_app(window: Window) -> str:
    seen = {m["seq"]: m["delta"] for m in window.all("assistant_reasoning") if m.get("for_app")}
    return "".join(seen[seq] for seq in sorted(seen))


@job(
    "Killed in the very last line of a job, the app has the report afterwards, once, and the job "
    "ends.",
    may_swap=WOKEN,
)
async def killed_in_the_last_line(j: Job) -> None:
    _begins(j)
    j.model.will(
        say(f"{CHECKED}\n\n", "Goal: m", wait("never"), "et", asked="exit code: 0"),
        # The cut turn goes on by itself: the same question again.
        say(f"{CHECKED}\n\nGoal: met", asked="exit code: 0"),
    )
    window = await j.open_chat()
    await window.write(ASKED)
    for _ in range(2):  # the check, and the same in the round at the end
        await window.approve()
    await _asked_for(j, 7)
    await j.saved(REPORT)
    equal(window.answer(), REPORT, "the answer while the app still asks")
    await j.engine.kill()
    await j.start()
    await window.come_back()
    end = await window.end()
    equal((end["failed"], end["outcome"], end["needs"]), (False, "checked", []), "how it ended")
    equal(end["card"], {"state": "done", "line": None, "more": 0, "wakes": False}, "the card")
    equal(window.answer(), REPORT, "the answer")
    # A window that opens the chat afterwards reads the same.
    await window.show(window.chat)
    equal(window.answer(), REPORT, "the answer in the chat opened again")
    holds(_said_to_the_app(window), "Goal: met", "what the agent said to the app")


@job("A report that was wrong is followed by the new one, and neither holds a word for the app.")
async def corrected_report(j: Job) -> None:
    _begins(j)
    fixed = "<h1>Flowers</h1>\n<p>9 to 18, Monday to Friday</p>\n"
    j.model.will(
        call("fs_write", path="index.html", content=fixed, asked="exit code: 0"),
        call("shell", command=LOOK),
        say(f"My report was wrong.\n\nNew reply:\n{NEW}\n\nGoal: met", asked="exit code: 0"),
        call("shell", command=LOOK, asked="Review round 2"),
        say(f"{CHECKED}\n\nGoal: met"),
        say("At nine.", asked="When do you open?"),
    )
    window = await j.open_chat()
    end = await window.say(ASKED, approving=True)
    equal((end["outcome"], end["needs"]), ("checked", []), "how it ended")
    equal(end["card"], {"state": "done", "line": None, "more": 0, "wakes": False}, "the card")
    equal(window.answer(), REPORT + NEW, "the two reports")
    equal([m["corrects"] for m in window.all("assistant_model") if m["corrects"]], [True], "marks")
    for word in ("Goal:", "New reply:", "My report was wrong."):
        lacks(window.answer(), word, "the answer")
        holds(_said_to_the_app(window), word, "what the agent said to the app")
    # The agent itself still knows every word it said.
    await window.say("When do you open?")
    holds(j.model.calls[-1].text, "My report was wrong.", "what the model was told")
