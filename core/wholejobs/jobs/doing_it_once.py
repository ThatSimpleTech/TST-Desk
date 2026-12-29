"""A check never does the work again, and code edited after its tests is still sent back."""

import re

from wholejobs import Answer, Job, Message, Request, call, equal, holds, job, say, together

SEND, LOOK, READ = "./send.sh", "./mail --sent", "cat report.md"
LETTERS, REPORT = "Send the letters", "Write report.md"
GUESTS = ["ann@example.com", "bob@example.com", "cleo@example.com"]

#: Every way in which the app may order the check of a step to be run.
_RUN_IT = re.compile(r"\brun (its|the|each|each item's|the item's own) check\b", re.IGNORECASE)


def _told_to_run(request: Request) -> bool:
    """A step went back or a review began, and the app says to run the check."""
    told = [line for line in request.new.splitlines() if _RUN_IT.search(line)]
    return ("Reopened:" in request.new or "Review round" in request.new) and bool(told)


def _steps(letters: str, report: str) -> Answer:
    """The list. What sends the letters is the check that they were sent, too."""
    tasks = [
        {"content": LETTERS, "status": letters, "check": SEND},
        {"content": REPORT, "status": report, "check": READ},
    ]
    goal = {"request": "Invite all", "quality": "Each once", "check": LOOK}
    return call("task_list", tasks=tasks, goal=goal)


async def _sends(j: Job, *looks: Answer) -> Message:
    """The agent sends the letters, makes *looks*, and writes the report as it ticks that off.

    It does what the app says, word for word: told to run the check, it runs ``./send.sh``.
    """
    j.put("guests.txt", "\n".join(GUESTS) + "\n")
    j.put("send.sh", '#!/bin/sh\nwhile read -r who; do ./mail "$who"; done < guests.txt\n')
    sent = 'if [ "$1" = --sent ]; then cat .sent; else echo "$1" >> .sent; echo "to $1"; fi'
    j.put("mail", f"#!/bin/sh\n{sent}\n")
    for name in ("send.sh", "mail"):
        (j.work / name).chmod(0o755)
    j.model.when(_told_to_run, call("shell", command=SEND), always=True)
    j.model.will(
        _steps("in_progress", "pending"),
        call("shell", command=SEND),
        *looks,
        together(
            call("fs_write", path="report.md", content="All three were invited.\n"),
            _steps("done", "in_progress"),
        ),
        together(say("Yes, all three have it."), call("shell", command=READ)),
        _steps("done", "done"),
        say("Yes, the report names them.\n\nAll three are invited.", asked="You marked"),
        call("shell", command=f"{LOOK} && {READ}"),
        say("Goal: met", asked="All three were invited."),
    )
    window = await j.open_chat()
    end = await window.say("Invite everybody on the list.", approving=True)
    equal(j.read(".sent").split(), GUESTS, "who got a letter, and how often")
    equal(end["outcome"], "checked", "how the turn ended")
    holds(window.answer(), "All three are invited.", "the answer")
    return end


@job("Letters that were sent and looked at do not go out again for the report written after them.")
async def letters_go_out_once(j: Job) -> None:
    await _sends(j, call("shell", command=LOOK, asked="to ann"))


@job("Asked for a check of what it sent, an agent that obeys looks, and sends nothing twice.")
async def letters_are_looked_at(j: Job) -> None:
    j.model.when(
        lambda request: "Reopened:" in request.new and "Check the result now" in request.new,
        call("shell", command=LOOK, asked=[LETTERS, "what went out would go out twice"]),
    )
    await _sends(j)


@job("Code that is edited after its tests ran goes back, and the tests find what the edit broke.")
async def code_after_its_tests(j: Job) -> None:
    code, notes, test = "Write add.sh", "Write notes.md", "sh test.sh"

    def steps(first: str, second: str) -> Answer:
        tasks = [
            {"content": code, "status": first, "check": test},
            {"content": notes, "status": second, "check": "cat notes.md"},
        ]
        goal = {"request": "Add numbers", "quality": "Right", "check": test}
        return call("task_list", tasks=tasks, goal=goal)

    right, wrong = (f"echo $(($1 {sign} $2))\n" for sign in "+-")
    j.put("test.sh", 'test "$(sh add.sh 2 3)" = 5 || { echo 2 and 3 are 5; exit 1; }\n')
    back = [f"Reopened: {code}. Yes needs a check", f"Run its check ({test}) now."]
    j.model.will(
        steps("in_progress", "pending"),
        call("fs_write", path="add.sh", content=right),
        call("shell", command=test),
        together(call("fs_write", path="add.sh", content=wrong), steps("done", "in_progress")),
        together(say("Yes, the tests passed."), call("fs_list", path=".")),
        call("shell", command=test, asked=back),
        call("fs_write", path="add.sh", content=right, asked="2 and 3 are 5"),
        call("shell", command=test),
        together(call("fs_write", path="notes.md", content="It adds.\n"), steps("done", "done")),
        together(say("Yes, the tests pass."), call("shell", command=f"{test} && cat notes.md")),
        steps("done", "done"),
        say("Yes, the tests pass.\n\nadd.sh adds.", asked="You marked"),
        call("shell", command=f"{test} && cat notes.md", asked="Review round 1"),
        say("Goal: met", asked="It adds."),
    )
    window = await j.open_chat()
    end = await window.say("Write add.sh, and notes about it.", approving=True)
    equal(j.read("add.sh"), right, "the code at the end")
    equal(end["outcome"], "checked", "how the turn ended")
