"""A piece of work from the request to the end of its turn, with the settings as shipped."""

from typing import Any

from wholejobs import Job, call, equal, holds, job, lacks, reviewed, say, todo

STEP = "Change notes.txt"
CHECK = "diff notes.txt wanted.txt"
ASK = "Make notes.txt like wanted.txt."
COMPARE = "Before you end, compare"


def _files(j: Job) -> None:
    j.put("notes.txt", "hello\n")
    j.put("wanted.txt", "hello world\n")


def _edited() -> tuple[Any, ...]:
    """The work itself: three calls."""
    return (
        call("fs_read", path="notes.txt", asked=ASK),
        todo((STEP, "in_progress"), goal="notes.txt says hello world", asked="1: hello"),
        call("fs_edit", path="notes.txt", old_string="hello", new_string="hello world"),
    )


def _done(end: dict[str, Any], window: Any, *, reviews: int) -> None:
    equal((end["outcome"], end["needs"]), ("checked", []), "how the turn ended")
    started = [e for e in window.all("todo_loop") if e["kind"] == "review_started"]
    equal(len(started), reviews, "review rounds")


@job("A small piece of work with a goal, a list, an edit and a check ends as done, unreviewed.")
async def small_work_ends_done(j: Job) -> None:
    _files(j)
    j.model.will(
        *_edited(),
        call("shell", command=CHECK, asked="replaced 1 occurrence"),
        todo((STEP, "done", "diff finds nothing"), asked="exit code: 0"),
        say("notes.txt says ", "hello world now.\n\nGoal: met", asked=COMPARE),
    )
    window = await j.open_chat()
    end = await window.say(ASK, approving=True)
    _done(end, window, reviews=0)
    equal(j.read("notes.txt"), "hello world\n", "notes.txt")
    holds(window.answer(), "notes.txt says hello world now.", "the answer")
    equal(len(j.model.calls), 6, "calls to the model")


@job("One step ticked off without a check: it is asked for one, and ends once that passed.")
async def small_work_without_a_check(j: Job) -> None:
    _files(j)
    j.model.will(
        *_edited(),
        todo((STEP, "done", "looks right"), asked="replaced 1 occurrence"),
        call("shell", command=CHECK, asked="You marked"),
        say("Yes, the diff.\n\nnotes.txt says hello world now.", asked="exit code: 0"),
        say("Goal: met", asked=COMPARE),
    )
    window = await j.open_chat()
    _done(await window.say(ASK, approving=True), window, reviews=0)
    holds(window.answer(), "notes.txt says hello world now.", "the answer")


@job("One step, and something is still missing: it goes on the list, and then a review comes.")
async def small_work_that_lacks_something(j: Job) -> None:
    _files(j)
    j.model.will(
        *_edited(),
        call("shell", command=CHECK),
        todo((STEP, "done", "diff finds nothing"), asked="exit code: 0"),
        say("Goal: not met, the copy in other.txt", asked=COMPARE),
        call("fs_write", path="other.txt", content="hello world\n", asked="the copy in other.txt"),
        call("shell", command=CHECK),
        say("Both files say hello world.\n\nGoal: met"),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Nothing to fix.\n\nGoal: met", asked="exit code: 0"),
    )
    window = await j.open_chat()
    _done(await window.say(ASK, approving=True), window, reviews=1)
    equal(j.read("other.txt"), "hello world\n", "the copy")


@job("A page that the agent changed and did not look at is reviewed, also when a check passed.")
async def page_that_nobody_looked_at(j: Job) -> None:
    check = "test -s page.html"
    j.model.will(
        todo((STEP, "in_progress"), goal="A page with a house"),
        call("fs_write", path="page.html", content="<p>house</p>\n"),
        call("shell", command=check),
        *reviewed(STEP, check, "The page is there."),
    )
    window = await j.open_chat()
    _done(await window.say("Draw a house in page.html.", approving=True), window, reviews=1)


@job("A long look around that changes nothing gets an answer, and no list is asked for.")
async def question_gets_no_list(j: Job) -> None:
    names = [f"part{n}.txt" for n in range(10)]
    for name in names:
        j.put(name, f"{name} says {len(name)}\n")
    j.model.will(
        *(call("fs_read", path=name) for name in names),
        say("Each says how long its name is."),
        say("Goal: met"),
    )
    window = await j.open_chat()
    end = await window.say("What do the ten parts say?")
    holds(window.answer(), "Each says how long its name is.", "the answer")
    equal((end["needs"], window.all("task_list")), ([], []), "what is left, and the lists")
    for request in j.model.calls:
        lacks(request.text, "has no todo list yet", "what the model is asked")
