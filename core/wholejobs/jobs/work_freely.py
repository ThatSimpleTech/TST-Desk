"""One chat asks before each command, the next one works freely, and so does a scheduled job."""

import asyncio

from wholejobs import Answer, Job, Window, call, ending, equal, job, todo, true

STEP = "Fill the lists"
CHECK = "test -s two.txt"


def _work(who: str) -> tuple[Answer, ...]:
    """Two commands that change something, then the way to a good end, which runs a third twice."""
    return (
        todo((STEP, "in_progress"), goal="Two lists", asked=f"Fill the lists for {who}"),
        call("shell", command=f"echo {who} >> one.txt"),
        call("shell", command=f"echo {who} >> two.txt", asked="exit code: 0"),
        call("shell", command=CHECK, asked="exit code: 0"),
        *ending(STEP, CHECK, f"The lists for {who} are there."),
    )


def _cards(window: Window) -> int:
    """How often the chat on the screen has asked the person for leave.

    A chat that is shown again comes from its start, with the cards it had.
    """
    return len({m["tool_call_id"] for m in window.of_chat() if m["type"] == "approval_request"})


async def _checked(j: Job) -> None:
    """Until the schedule says that the run ended well; the job's time ends a wait for nothing."""
    while True:
        if '"checked"' in (j.data / "scheduler/jobs.json").read_text("utf-8"):
            return
        await asyncio.sleep(0.05)


@job(
    "A chat asks for each command until its person lets it work freely; another chat in the "
    "same folder goes on asking, and a restart changes neither.",
)
async def one_chat_works_freely(j: Job) -> None:
    window = await j.open_chat()
    asks = window.chat
    j.model.will(*_work("Ada"))
    end = await window.say("Fill the lists for Ada", approving=True)
    equal(end["outcome"], "checked", "how the turn ended in the chat that asks")
    equal(_cards(window), 4, "the cards in the chat that asks")

    free = await window.new_chat()
    told = await window.ask(
        "set_permissions", "chat_permissions", permissions="free", session_id=free
    )
    equal(told["permissions"], "free", "what the window is told of the second chat")
    j.model.will(*_work("Bo"))
    end = await window.say("Fill the lists for Bo")
    equal(end["outcome"], "checked", "how the turn ended in the chat that works freely")
    equal(_cards(window), 0, "the cards in the chat that works freely")
    equal(j.read("two.txt"), "Ada\nBo\n", "what both have done")

    await j.engine.end()
    await j.start()
    await window.come_back()
    j.model.will(*_work("Cy"))
    await window.say("Fill the lists for Cy")
    equal(_cards(window), 0, "the cards of the free chat after a restart")
    state = await window.ask("get_setup_state", "setup_state")
    true(not state["skip_all_approvals"], "the switch for all chats went on")

    await window.show(asks)
    j.model.will(*_work("Di"))
    await window.say("Fill the lists for Di", approving=True)
    equal(_cards(window), 8, "the cards of the chat that asks after all this")
    equal(j.read("one.txt"), "Ada\nBo\nCy\nDi\n", "what all four turns have done")


@job(
    "A scheduled job that works freely comes to its end with nobody there and no question.",
    long=True,
)
async def free_job_asks_nobody(j: Job) -> None:
    window = await j.open_chat()
    j.model.will(*_work("Ada"))
    saved = await window.ask(
        "save_job",
        "job_list",
        instruction="Fill the lists for Ada",
        workspace=str(j.work),
        next_run="2026-01-05T09:00:00+00:00",
        deliver_to="window",
        permissions="free",
    )
    equal(saved["jobs"][0]["permissions"], "free", "what the schedule shows of the job")
    await window.leave()
    await _checked(j)
    await j.saved()
    await window.come_back()
    (entry,) = (await window.ask("list_jobs", "job_list"))["jobs"]
    equal((entry["last_status"], entry["last_outcome"]), ("ok", "checked"), "the receipt")
    await window.show(entry["last_session_id"])
    equal(_cards(window), 0, "the cards of the run")
    equal(j.read("two.txt"), "Ada\n", "what it has done")
