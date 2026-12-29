"""A long to-do list: written once, then changed, and always whole in front of the model."""

from collections.abc import Callable
from typing import Any

from wholejobs import Answer, Job, Request, call, equal, holds, job, say, together, true

GOAL = {"request": "Sixty small parts", "quality": "None is missing", "check": "Count them"}
PLEASE = "Write the sixty parts of the book."
#: A list holds this many steps: the model adds the last ten parts when it has written thirty,
#: and the ten oldest make room.
FULL, AT, MORE = 50, 30, 10


def name(n: int) -> str:
    """What the step for part *n* says."""
    return f"Write part {n} of the sixty parts of the book, with its date and its place"


def check(n: int) -> str:
    """How it is checked."""
    return f"Read part {n} again, and hold its date and place against notes.txt"


def note(n: int) -> str:
    """What the model says of it when it is done."""
    return f"Part {n} stands; its date and its place are those of notes.txt"


def new(n: int, status: str = "pending") -> dict[str, Any]:
    """The step in full."""
    return {"content": name(n), "status": status, "check": check(n)}


def shows(done: int) -> Callable[[Request], None]:
    """That a request ends with the list: each open step whole, each done one by its name."""
    parts = range(1, FULL + 1) if done < AT else range(MORE + 1, FULL + MORE + 1)

    def look(request: Request) -> None:
        lines = request.new.rpartition("[Todo list, kept in view")[2].splitlines()
        for at, n in enumerate(parts, 1):
            state = "done" if n <= done else "in progress" if n == done + 1 else "pending"
            line = f"{at}. [{state}] {name(n)}" + ("" if n <= done else f" | check: {check(n)}")
            true(line in lines, f"after {done} parts the list holds: {line}")

    return look


def writes(n: int, step: Callable[[int, int], Answer]) -> Answer:
    """Part *n* in one reply: a word on the part before it, the file, a look at it, and what
    *step* says of the list, where the part stands at the place it is given."""
    said = f"Yes, part {n - 1} is right." if n > 1 else "I begin."
    file = {"path": f"parts/{n}.txt"}
    work = call("fs_write", **file, content=f"Part {n}\n"), call("fs_read", **file)
    return together(say(said, asked=shows(n - 1)), *work, step(n, n - MORE if n > AT else n))


def change(n: int, at: int) -> Answer:
    """The step at place *at* is done and the next one begun."""
    tasks = [{"n": at, "status": "done", "note": note(n)}]
    if n < FULL + MORE:
        tasks.append({"n": at + 1, "status": "in_progress"})
    if n == AT:
        tasks += [{"n": 0, **new(k)} for k in range(FULL + 1, FULL + MORE + 1)]
    return call("task_list", tasks=tasks)


def whole(n: int, _at: int) -> Answer:
    """The same as the list written anew, as every model did before and small ones may do."""
    last = FULL + MORE if n >= AT else FULL
    done = [{**new(k, "done"), "note": note(k)} for k in range(last - FULL + 1, n + 1)]
    begun = [new(k, "in_progress" if k == n + 1 else "pending") for k in range(n + 1, last + 1)]
    return call("task_list", tasks=[*done, *begun])


async def sixty(j: Job, step: Callable[[int, int], Answer]) -> int:
    """The whole piece of work; how many letters of lists the model wrote."""
    j.put("notes.txt", "Dates and places\n")
    j.put("check.sh", "test $(ls parts | wc -l) = 60 && echo all sixty\n")
    first = [new(n, "in_progress" if n == 1 else "pending") for n in range(1, FULL + 1)]
    j.model.will(
        call("task_list", tasks=first, goal=GOAL, asked=PLEASE),
        *(writes(n, step) for n in range(1, FULL + MORE + 1)),
        say("Yes, part 60 is right.\n\nAll sixty parts are written.", asked=shows(FULL + MORE)),
        call("shell", command="sh check.sh", asked="Review round 1"),
        say("Goal: met", asked="all sixty"),
    )
    window = await j.open_chat()
    end = await window.say(PLEASE, approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    rows = window.all("task_list")[-1]["items"]
    parts = range(MORE + 1, FULL + MORE + 1)
    equal([r["content"] for r in rows], [name(n) for n in parts], "the steps")
    equal([r["status"] for r in rows], ["done"] * FULL, "how they stand")
    equal([r["note"] for r in rows], [note(n) for n in parts], "what the model said of them")
    # The review has every check and every note of the finished steps in view.
    seen = j.model.calls[-2].new
    for n in parts:
        holds(seen, f"[done] {name(n)} | check: {check(n)} | note: {note(n)}", "the review")
    # Each request has the reply before it whole; older ones may be folded.
    said = [[m for m in r.messages if m["role"] == "assistant"][-1:] for r in j.model.calls]
    made = [c["function"] for last in said for m in last for c in m.get("tool_calls") or []]
    return sum(len(c["arguments"]) for c in made if c["name"] == "task_list")


@job(
    "Sixty steps are worked off by small changes, and each open one stays whole in view.",
    long=True,
)
async def long_list_by_changes(j: Job) -> None:
    # The first list, and for each part some hundred letters and its note; whole lists: 600,000.
    typed = await sixty(j, change)
    true(typed < 30_000, f"the model wrote {typed} letters of lists")


@job("A model that writes its long list anew at each step gets to the same end.", long=True)
async def long_list_written_anew(j: Job) -> None:
    typed = await sixty(j, whole)
    true(typed > 300_000, f"the model wrote {typed} letters of lists")
