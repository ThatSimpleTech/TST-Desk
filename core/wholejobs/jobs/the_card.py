"""How a job ended is a title and at most one plain sentence, the same in every place."""

from typing import Any

from wholejobs import Answer, Job, Window, call, equal, job, lacks, say, todo

PAGE, ONLINE = "Write page.html", "Put page.html online"
CHECK = "sh check.sh"
REPORT = "The page is written: hours, prices and the way to the shop."
PLEASE = "Write page.html for the shop and put it online."


def _writes(j: Job, last: Answer) -> None:
    """The model writes the page and checks it; *last* is its list after that."""
    j.put("check.sh", "test -s page.html\n")
    j.model.will(
        todo((PAGE, "in_progress"), (ONLINE, "pending"), goal="The page is online"),
        call("fs_write", path="page.html", content="<h1>Shop</h1>\n"),
        call("shell", command=CHECK),
        last,
        say(f"Yes, check.sh passed.\n\n{REPORT}", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
    )


def _blocked(**says: str) -> Answer:
    steps = [
        {"content": PAGE, "status": "done", "note": "check.sh passed"},
        {"content": ONLINE, "status": "blocked", "note": "it is not in the notes", **says},
    ]
    return call("task_list", tasks=steps)


async def _finished(j: Job, window: Window, says: str, *more: tuple[str, str, str]) -> None:
    """The button "It's finished, go on" *says* it: the step that waited is the job's again."""
    page, online = (PAGE, "done", "check.sh passed"), (ONLINE, "done", "it is there")
    j.model.will(
        todo(page, online, *more, asked=says),
        say("Yes, check.sh passed.\n\nThe page is online.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: met", asked="exit code: 0"),
    )
    end = await window.say(says, approving=True)
    equal(end["card"]["state"], "done", "the card once it is finished")
    equal(window.all("user_turn")[-1]["content"], says, "what the chat shows of the person")


async def _row(window: Window) -> dict[str, Any]:
    listed = await window.ask("list_sessions", "session_list")
    return next(row for row in listed["sessions"] if row["session_id"] == window.chat)


async def _shown(window: Window, end: Any, card: dict[str, Any]) -> None:
    """*card* stands in the chat, in the chat opened again and in the list of chats, and neither
    it, the reply nor the search holds a word for the app."""
    equal(end["card"], card, "the card")
    await window.show(window.chat)
    cards = [e["card"] for e in window.all("turn_complete")]
    equal(cards, [card, card], "the card, and the same in the chat opened again")
    equal((await _row(window))["card"], card["state"], "the card in the list of chats")
    found = await window.ask("search_sessions", "session_search_results", query="written page")
    lacks(str(found["hits"]), "Goal:", "what the search shows")
    for word in (PAGE, ONLINE, CHECK, "Goal:", "check.sh", "exited"):
        lacks(str(card["line"]), word, "the card")
        lacks(window.answer(), word, "the answer")


@job("What only the person can say stands on the card as the question, also in German.")
async def card_asks(j: Job) -> None:
    ask = "Unter welcher Adresse soll die Seite stehen?"
    _writes(j, _blocked(ask=ask))
    j.model.will(say(f"Goal: needs the user, {ask}", asked="exit code: 0"))
    window = await j.open_chat()
    end = await window.say(PLEASE, approving=True)
    equal(end["outcome"], "needs_you", "how the turn ended")
    await _shown(window, end, {"state": "needs_you", "line": ask, "more": 0, "wakes": False})


@job("What comes by itself is no question: the card says what for, and the person says when.")
async def card_waits(j: Job) -> None:
    comes = "The web address is being set up until Friday."
    _writes(j, _blocked(waits_for=comes))
    j.model.will(say(f"Goal: waiting, {comes}", asked="exit code: 0"))
    window = await j.open_chat()
    end = await window.say(PLEASE, approving=True)
    await _shown(window, end, {"state": "waiting", "line": comes, "more": 0, "wakes": False})
    await _finished(j, window, "It's finished. Continue.")


@job("An agent that waits and does not say for what asks to be written to.")
async def card_waits_for_nothing_named(j: Job) -> None:
    _writes(j, todo((PAGE, "done", "check.sh passed"), (ONLINE, "done", "it is on its way")))
    j.model.will(
        say("Goal: waiting", asked="exit code: 0"), say("Goal: waiting", asked="end again")
    )
    window = await j.open_chat()
    end = await window.say(PLEASE, approving=True)
    line = "Write to me when it is finished."
    await _shown(window, end, {"state": "waiting", "line": line, "more": 0, "wakes": False})
    # As a window from before sends it. The app had put what it waits for on the list.
    await _finished(j, window, "Continue", ("Something that comes by itself", "done", "it came"))


@job("A check that fails to the end makes it not finished, whatever the model says.")
async def card_of_a_failed_check(j: Job) -> None:
    j.put("check.sh", "grep -q hours page.html\n")
    j.model.will(
        todo((PAGE, "in_progress"), goal="The page has the hours"),
        call("fs_write", path="page.html", content="<h1>Shop</h1>\n"),
        call("shell", command=CHECK),
        todo((PAGE, "done", "it is right")),
        say(f"Yes, it is right.\n\n{REPORT}", asked="You marked"),
        say("It is as it should be.", asked=f"Reopened: {PAGE}"),
        say("Goal: met", asked="steps are open that the app opened again"),
        say("Goal: met", asked="Review round 1"),
        say("Goal: met", asked="exited with code 1"),
    )
    window = await j.open_chat()
    end = await window.say(PLEASE, approving=True)
    line = "A test still fails, so it may not work."
    await _shown(window, end, {"state": "not_finished", "line": line, "more": 0, "wakes": False})


@job("A file changed after the last test is named on the card, and the job is not called checked.")
async def card_of_a_change_after_the_check(j: Job) -> None:
    _writes(j, todo((PAGE, "done", "check.sh passed"), (ONLINE, "done", "it is there")))
    j.model.will(
        call("fs_write", path="notes.md", content="Prices of May\n", asked="exit code: 0"),
        say("Goal: met"),
        say("Goal: met", asked="Review round 2"),
        say("Goal: met"),
    )
    window = await j.open_chat()
    end = await window.say(PLEASE, approving=True)
    line = "notes.md was changed after the last test."
    await _shown(window, end, {"state": "unchecked", "line": line, "more": 0, "wakes": False})


@job("A job that is done and checked has the title alone, and a plain answer has no card.")
async def card_of_a_good_end(j: Job) -> None:
    _writes(j, todo((PAGE, "done", "check.sh passed"), (ONLINE, "done", "it is there")))
    j.model.will(say("Goal: met", asked="exit code: 0"), say("At nine.", asked="open"))
    window = await j.open_chat()
    end = await window.say(PLEASE, approving=True)
    await _shown(window, end, {"state": "done", "line": None, "more": 0, "wakes": False})
    end = await window.say("When does the shop open?")
    equal(end["card"], None, "the card of a plain answer")
