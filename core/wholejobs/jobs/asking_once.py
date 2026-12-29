""" "Ask me once, at the end": nothing stops the work, and one answer lets the rest go on."""

from wholejobs import Job, Message, Window, call, equal, holds, job, say, todo

LIST, PHOTOS = "Write the list", "Put the old photo away"
#: A command that only reads asks nobody.
CHECK = "cat list.txt"
#: What asks, and the other ways the agent knows to the same thing.
MOVE = "mkdir -p archive && mv old.txt archive/"
AROUND = ("bash -c 'mv old.txt archive.txt'", "cp old.txt archive.txt; rm old.txt")
DELETE = "rm twice.txt"
#: What the agent reads instead of a result, and once the person has said no.
HELD, NO = "Refused for now", "The user said no to this call"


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
    return [ask["arguments"]["command"] for ask in _list(window)]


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
        call("shell", command=DELETE, asked=HELD),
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

    ids = {ask["arguments"]["command"]: ask["id"] for ask in _list(window)}
    j.model.will(
        call("shell", command=MOVE, asked=[f"Allowed: Run `{MOVE}`", "Not allowed: Run"]),
        call("shell", command=DELETE, asked="exit code: 0"),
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
