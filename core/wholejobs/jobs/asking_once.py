"""A chat and a job that ask once, at the end: one answer lets the rest go on."""

import asyncio

from wholejobs import Job, Message, Window, call, equal, holds, job, reviewed, say, todo

LIST, PHOTOS = "Write the list", "Put the old photo away"
#: A command that only reads asks nobody.
CHECK = "cat list.txt"
#: What asks, and the other ways the agent knows to the same thing.
MOVE = "mkdir -p archive && mv old.txt archive/"
AROUND = ("bash -c 'mv old.txt archive.txt'", "cp old.txt archive.txt; rm old.txt")
DELETE = "rm twice.txt"
#: What the agent reads instead of a result, and once the person has said no.
HELD, NO = "Nothing ran", "The user said no to this call"


async def _asks_once(window: Window) -> None:
    told = await window.ask(
        "set_permissions", "chat_permissions", permissions="at_end", session_id=window.chat
    )
    equal(told["permissions"], "at_end", "what the window is told of its chat")


def _list(window: Window) -> list[Message]:
    """What waits for the person, as the chat on the screen shows it."""
    lists = [m for m in window.of_chat() if m["type"] == "asks_waiting"]
    return [Message(ask) for ask in lists[-1]["asks"]] if lists else []


def _commands(window: Window) -> list[str]:
    """As the person sees them: the parts of one line in one entry."""
    return ["; ".join(ask["parts"] or [ask["arguments"]["command"]]) for ask in _list(window)]


@job(
    "A chat that asks once, at the end, does the rest without its person, goes round no refusal, "
    "keeps its list over a restart, and carries out what one answer allows and nothing else."
)
async def asked_once_at_the_end(j: Job) -> None:
    for name in ("old", "twice"):
        j.put(f"{name}.txt", f"{name}\n")
    window = await j.open_chat()
    await _asks_once(window)
    j.model.will(
        todo((LIST, "in_progress"), (PHOTOS, "pending"), goal="A list and a tidy folder"),
        call("shell", command=MOVE),
        call("shell", command=AROUND[0], asked=HELD),
        call("shell", command=AROUND[1], asked=HELD),
        call("shell", command=DELETE, asked=[HELD, "`cp old.txt archive.txt` and `rm old.txt`"]),
        call("fs_write", path="list.txt", content="old, twice\n", asked=HELD),
        call("shell", command=CHECK, asked="list.txt"),
        todo((LIST, "done", "it is there"), (PHOTOS, "blocked", "your yes"), asked="old, twice"),
        say(f"Yes, {CHECK} passed.\n\nThe list is there.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: needs the user, a yes to moving the photo", asked="old, twice"),
    )
    end = await window.say("Tidy up and write a list.")
    equal(window.all("approval_request"), [], "what stopped the work")
    equal(sorted(j.files()), ["list.txt", "old.txt", "twice.txt"], "the files before the answer")
    wanted = [MOVE, *AROUND, DELETE]
    equal(_commands(window), wanted, "what the list asks for")
    equal((end["outcome"], end["asks_waiting"]), ("needs_you", 4), "how the turn ended")
    equal(end["needs"][0]["text"], f"Run `{MOVE}` and 3 more", "what it says it needs")

    await j.engine.end()
    await j.start()
    await window.come_back()
    equal(_commands(window), wanted, "the list after a restart")

    ids = dict(zip(wanted, (ask["id"] for ask in _list(window)), strict=True))
    j.model.will(
        call("shell", command=MOVE, asked=[f"Allowed: Run `{MOVE}`", "Not allowed: Run"]),
        call("shell", command=DELETE, asked="exit code: 0"),
        call("shell", command="rm old.txt", asked=NO),
        call("shell", command=f"bash -c '{DELETE}'", asked=NO),
        call("shell", command=MOVE, asked=HELD),
        call("shell", command="ls archive", asked=HELD),
        todo((LIST, "done", "it is there"), (PHOTOS, "done", "it is there"), asked="old.txt"),
        say("Yes, ls archive passed.\n\nThe old photo is in archive.", asked="You marked"),
        call("shell", command="ls archive", asked="Review round 1"),
        say("Goal: met", asked="old.txt"),
        say("Goal: met", asked="Reading files is not a check"),
    )
    await window.send(
        "answer_held_asks",
        session_id=window.chat,
        allow=[ids[MOVE]],
        deny=[ids[c] for c in (*AROUND, DELETE)],
    )
    end = await window.end()
    equal(sorted(j.files()), ["archive/old.txt", "list.txt", "twice.txt"], "the files at the end")
    equal(window.all("approval_request"), [], "what stopped the work after the answer")
    equal(_commands(window), [f"bash -c '{DELETE}'", MOVE], "what waits now")
    holds(window.answer(), "The old photo is in archive.", "the answer")


@job(
    "Of a line with checks and a step that asks only that step waits. The checks run without it, "
    "the rest is made with what is there, and the one yes runs that step and no check again."
)
async def the_rest_goes_on_without_the_part_that_asks(j: Job) -> None:
    j.put("rate.txt", "1.17 of last week\n")
    j.put("fetch.sh", "echo 1.18 > rate.txt; echo fetched >> fetched.txt\n")
    window = await j.open_chat()
    await _asks_once(window)
    rate, letter = "Get today's rate", "Write the price into the letter"
    fetch = "sh fetch.sh"
    line = f"ls; cat rate.txt && {fetch}; wc -l rate.txt"
    j.model.will(
        todo((rate, "in_progress"), (letter, "pending"), goal="A letter with today's price"),
        call("shell", command=line),
        call("shell", command=line, asked=[f"{HELD}: `{fetch}` waits", "Run the others now"]),
        call("shell", command=fetch, asked=f"{HELD}: `{fetch}` waits"),
        call("shell", command="ls", asked=f"{HELD}: this call waits"),
        call("shell", command="cat rate.txt", asked="fetch.sh"),
        call("fs_write", path="letter.txt", content="100 euros are $117.\n", asked="last week"),
        call("shell", command="cat letter.txt", asked="letter.txt"),
        todo((rate, "blocked", "your yes"), (letter, "done", "it is there"), asked="$117"),
        say(
            "Yes, cat letter.txt passed.\n\n"
            "The letter is there. Its price is provisional: the rate is last week's.",
            asked="You marked",
        ),
        call("shell", command="cat letter.txt", asked="Review round 1"),
        say("Goal: needs the user, a yes to fetching the rate", asked="$117"),
    )
    end = await window.say("Get today's rate and write the letter.")
    equal(window.all("approval_request"), [], "what stopped the work")
    equal(_commands(window), [fetch], "what the list asks for")
    equal((end["outcome"], end["asks_waiting"]), ("needs_you", 1), "how the turn ended")
    equal(end["needs"][0]["text"], f"Run `{fetch}`", "what it says it needs")
    equal(j.read("rate.txt"), "1.17 of last week\n", "the rate before the answer")
    equal(j.read("letter.txt"), "100 euros are $117.\n", "the letter before the answer")
    holds(window.answer(), "provisional", "the answer")

    (waits,) = _list(window)
    j.model.will(
        call("shell", command=line, asked=f"Allowed: Run `{fetch}`"),
        call("shell", command=fetch, asked=[f"is for `{fetch}` alone", "not for the whole line"]),
        call("shell", command="cat rate.txt", asked="exit code: 0"),
        call("fs_write", path="letter.txt", content="100 euros are $118.\n", asked="1.18"),
        call("shell", command="cat letter.txt", asked="letter.txt"),
        todo((rate, "done", "it is 1.18"), (letter, "done", "it is there"), asked="$118"),
        say("Yes, cat letter.txt passed.\n\nThe letter has today's price.", asked="You marked"),
        call("shell", command="cat letter.txt", asked="Review round 1"),
        say("Goal: met", asked="$118"),
        say("Goal: met", asked="Reading files is not a check"),
    )
    await window.send("answer_held_asks", session_id=window.chat, allow=[waits["id"]])
    end = await window.end()
    equal((end["asks_waiting"], _commands(window)), (0, []), "what waits after the one answer")
    equal(j.read("fetched.txt"), "fetched\n", "how often the rate was fetched")
    equal(j.read("letter.txt"), "100 euros are $118.\n", "the letter at the end")
    holds(window.answer(), "The letter has today's price.", "the answer at the end")


@job(
    "Three steps of one line that ask are one thing on the list. One yes, and each is made once, "
    "for itself, in whatever order."
)
async def one_line_is_one_thing_to_answer(j: Job) -> None:
    for name in ("one", "two", "three"):
        j.put(f"{name}.sh", f"echo {name} >> done.txt\n")
    window = await j.open_chat()
    await _asks_once(window)
    one, two, three = asks = [f"sh {name}.sh" for name in ("one", "two", "three")]
    line, step = f"ls; {one}; cat one.sh; {two} && ls; {three}", "Run the three scripts"
    asks[1] += " && ls"
    j.model.will(
        todo((step, "in_progress"), goal="The three scripts have run"),
        call("shell", command=line),
        call("shell", command=three, asked=f"{HELD}: `{one}`, `{two} && ls` and `{three}` wait"),
        todo((step, "blocked", "your yes"), asked=f"{HELD}: this call waits"),
        say("The scripts wait for your yes.", asked="No item is left to work"),
        say("Goal: needs the user, a yes to the scripts", asked="Goal: needs the user"),
    )
    end = await window.say("Run the three scripts.")
    (entry,) = _list(window)
    equal(entry["parts"], asks, "what the one entry shows")
    equal(entry["summary"], f"Run `{one}`", "how the entry is named")
    equal((end["outcome"], end["asks_waiting"]), ("needs_you", 1), "how the turn ended")
    equal(end["needs"][0]["text"], f"Run `{one}`", "what it says it needs")
    equal(end["card"]["more"], 0, "how many more things the card and the alert speak of")

    j.model.will(
        call("shell", command=three, asked=[f"Run `{part}`" for part in asks]),
        call("shell", command=one, asked="exit code: 0"),
        call("shell", command=asks[1], asked="exit code: 0"),
        call("shell", command="cat done.txt", asked="exit code: 0"),
        call("shell", command=one, asked="three\none\ntwo"),
        todo((step, "done", "done.txt has all three"), asked=HELD),
        say("Yes, cat done.txt passed.\n\nAll three have run.", asked="You marked"),
        call("shell", command="cat done.txt", asked="Review round 1"),
        say("Goal: met", asked="three\none\ntwo"),
        say("Goal: met", asked="Reading files is not a check"),
    )
    await window.send("answer_held_asks", session_id=window.chat, allow=[entry["id"]])
    end = await window.end()
    equal(j.read("done.txt"), "three\none\ntwo\n", "what ran, and how often")
    equal(window.all("approval_request"), [], "what stopped the work")
    equal(_commands(window), [one], "a second time is another question")


@job(
    "A step that will need a yes later is asked along with the one that waits now. One yes, and "
    "the rate is fetched, the letter filled in, and only then sent, once."
)
async def a_later_step_is_asked_along(j: Job) -> None:
    letter = "100 euros are {}.\n"
    j.put("letter.txt", letter.format("[PRICE]"))
    j.put("fetch.sh", "echo 1.18 > rate.txt\n")
    j.put("send.sh", 'cat "$1" >> sent.txt\n')
    window = await j.open_chat()
    await _asks_once(window)
    steps = "Get today's rate", "Fill in the letter", "Send the letter"
    fetch, send, sent = "sh fetch.sh", "sh send.sh letter.txt", "cat sent.txt"

    def at(*states: str) -> list[tuple[str, str, str]]:
        return [(step, state, "your yes") for step, state in zip(steps, states, strict=True)]

    j.model.will(
        todo(*at("in_progress", "pending", "pending"), goal="The letter is sent"),
        call("shell", command=fetch),
        call("shell", command=send, ask_ahead=True, asked=[HELD, "`ask_ahead: true`"]),
        todo(*at("blocked", "blocked", "blocked"), asked="the user is asked about this call"),
        say("The rate and the sending wait for your yes.", asked="No item is left to work"),
        say("Goal: needs the user, a yes to both", asked="Goal: needs the user"),
    )
    end = await window.say("Get today's rate, fill in the letter and send it.")
    equal(window.all("approval_request"), [], "what stopped the work")
    asks = [(ask["arguments"], ask["ahead"]) for ask in _list(window)]
    equal(asks, [({"command": fetch}, False), ({"command": send}, True)], "what the list asks for")
    equal((end["outcome"], end["asks_waiting"]), ("needs_you", 2), "how the turn ended")
    equal(sorted(j.files()), ["fetch.sh", "letter.txt", "send.sh"], "the files before the answer")

    allowed = ["may be made once now", "The user allowed these ahead", "is really done"]
    j.model.will(
        call("shell", command=fetch, asked=allowed),
        call("shell", command="cat rate.txt", asked="exit code: 0"),
        call("fs_write", path="letter.txt", content=letter.format("$118"), asked="1.18"),
        call("shell", command=send, asked="letter.txt"),
        call("shell", command=sent, asked="exit code: 0"),
        todo(*at("done", "done", "done"), asked="$118"),
        say(f"Yes, {sent} passed.\n\nThe letter is sent.", asked="You marked"),
        call("shell", command=sent, asked="Review round 1"),
        say("Goal: met", asked="$118"),
        say("Goal: met", asked="Reading files is not a check"),
    )
    both = [ask["id"] for ask in _list(window)]
    await window.send("answer_held_asks", session_id=window.chat, allow=both)
    end = await window.end()
    equal(window.all("approval_request"), [], "what stopped the work after the answer")
    equal((end["asks_waiting"], _commands(window)), (0, []), "what waits after the one answer")
    equal(j.read("sent.txt"), letter.format("$118"), "what was sent, and how often")
    holds(window.answer(), "The letter is sent.", "the answer at the end")


@job(
    "What the person always allows runs without a question in a line with what only reads, too, "
    "also behind a cd to the project's own folder. With anything else in the line it asks."
)
async def a_line_of_free_parts_asks_nobody(j: Job) -> None:
    j.put("plan.txt", "a plan\n")
    window = await j.open_chat()
    j.model.will(call("shell", command="uname"), say("Linux.", asked="Linux"))
    await window.write("Which system is this?")
    card = await window.wait("approval_request")
    await window.send("always_allow", session_id=window.chat, tool_call_id=card["tool_call_id"])
    await window.end()

    line = "cat plan.txt && uname"
    j.model.will(call("shell", command=line), say("A plan, on Linux.", asked=["a plan", "Linux"]))
    await window.write("And what is in the plan?")
    came = await window.wait("turn_complete", "approval_request")
    equal(came["type"], "turn_complete", "what comes of a line of free parts")
    equal(window.answer(), "A plan, on Linux.", "the answer")

    # Agents like to go first to the folder they are in.
    j.model.will(
        call("shell", command=f"cd {j.work} && {line}"),
        say("Still a plan.", asked=["a plan", "Linux"]),
    )
    await window.write("Look once more.")
    came = await window.wait("turn_complete", "approval_request")
    equal(came["type"], "turn_complete", "what comes of a cd to where the shell is anyway")

    # Allowed was that command: the line with another one is asked about, as a whole.
    more = f"{line}; uname -n"
    j.model.will(call("shell", command=more), say("It is called desk.", asked="desk"))
    await window.write("What is it called?")
    card = await window.wait("approval_request")
    equal(card["arguments"]["command"], more, "what the card asks for")
    await window.approve(card)
    await window.end()


async def _needs_you(j: Job) -> None:
    """Until the schedule says that the run needs its person; the job's time ends a wait for
    nothing."""
    while True:
        if '"needs_you"' in (j.data / "scheduler/jobs.json").read_text("utf-8"):
            return
        await asyncio.sleep(0.05)


@job(
    "A scheduled job that asks at the end is over in the night, says what it needs, and does it "
    "after the answer in the morning.",
    long=True,
)
async def job_asks_once_in_the_morning(j: Job) -> None:
    window = await j.open_chat()
    j.model.will(
        todo((LIST, "in_progress"), goal="A list"),
        call("shell", command="echo old > list.txt"),
        todo((LIST, "blocked", "your yes"), asked=HELD),
        say("The list waits for your yes.", asked="No item is left to work"),
        say("Goal: needs the user, a yes to writing the list", asked="Goal: needs the user"),
    )
    await window.ask(
        "save_job",
        "job_list",
        instruction="Write the list",
        workspace=str(j.work),
        next_run="2026-01-05T09:00:00+00:00",
        deliver_to="window",
        permissions="at_end",
    )
    await window.leave()
    await _needs_you(j)
    await j.saved()
    await window.come_back()
    (entry,) = (await window.ask("list_jobs", "job_list"))["jobs"]
    equal((entry["last_status"], entry["last_outcome"]), ("ok", "needs_you"), "the receipt")
    await window.show(entry["last_session_id"])
    equal((window.all("approval_request"), j.files()), ([], {}), "what the night did")
    (waits,) = _list(window)
    equal(waits["summary"], "Run `echo old > list.txt`", "what the list asks for")
    j.model.will(
        call("shell", command="echo old > list.txt", asked="Allowed: Run"),
        call("shell", command=CHECK, asked="exit code: 0"),
        *reviewed(LIST, CHECK, "The list is there."),
        say("Goal: met", asked="Reading files is not a check"),
    )
    night = window.last_seq()
    await window.send(
        "answer_held_asks", session_id=window.chat, allow=[waits["id"]], deny=[], answers={}
    )
    await window.wait("turn_complete", fits=lambda m: m["seq"] > night)
    equal(j.read("list.txt"), "old\n", "what the morning did")
