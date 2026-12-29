"""What a review round knows of the one before it, and that the goal stays in it."""

from pathlib import Path
from typing import Any

from wholejobs import Answer, Job, Window, call, equal, holds, job, lacks, say, together, wait

LOOK = "sh look.sh"
GOAL = {"request": "Make a small website", "quality": "Easy to read", "check": LOOK}
GOOD, WORSE = "<h1>Welcome to the tea room</h1>", "<h1>Tea</h1>"
BEFORE = ".tst/scratch/*/before"
CHANGED = "Changed since the last review round: index.html"


def _steps(status: str = "done", **goal: str) -> Answer:
    tasks = [
        {"content": "Write the page", "status": status, "check": LOOK},
        {"content": "Give it a heading", "status": status, "check": LOOK},
    ]
    return call("task_list", tasks=tasks, goal={**GOAL, **goal})


def _built(j: Job) -> list[Answer]:
    """The page as the first version, up to the first review round."""
    j.put("look.sh", "grep '<h1>' index.html\n")
    return [
        _steps("in_progress"),
        call("fs_write", path="index.html", content=GOOD),
        call("shell", command=LOOK),
        _steps(),
        say("Yes, it has its heading.\n\nThe page is ready.", asked="You marked"),
    ]


def _loop(window: Window, kind: str) -> list[dict[str, Any]]:
    return [m for m in window.messages if m["type"] == "todo_loop" and m["kind"] == kind]


@job("A first version is named once; a round that made it worse is seen, and the older file back.")
async def the_older_file_comes_back(j: Job) -> None:
    there: list[Path] = []

    def older(request: Any) -> bool:
        there.extend(j.work.glob(BEFORE))
        holds(request.new, CHANGED, "the second round")
        holds(
            request.new,
            "/before/. Compare: where one was better, copy it back.",
            "the second round",
        )
        return True

    back = "cp .tst/scratch/*/before/index.html index.html"
    j.model.will(
        *_built(j),
        call("fs_write", path="index.html", content=WORSE, asked="Review round 1"),
        call("shell", command=LOOK),
        say("New reply:\nThe heading is short now.\n\nGoal: met"),
        call("shell", command=back, asked=older),
        call("shell", command=LOOK),
        say("New reply:\nThe page has its first heading again.\n\nGoal: met", asked=GOOD),
        call("shell", command=LOOK, asked=["Review round 3", CHANGED]),
        say("Goal: met", asked=GOOD),
    )
    window = await j.open_chat()
    end = await window.say("Make a small website for my tea room.", approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    equal(j.read("index.html"), GOOD, "the page at the end")
    rounds = [(m["round"], m["result"]) for m in _loop(window, "review_started")]
    equal(rounds, [(1, ["index.html"]), (2, []), (3, [])], "what each round named as ready")
    equal(len(there), 1, "folders of older files in the second round")
    equal(list(j.work.glob(BEFORE)), [], "folders of older files once the turn is over")
    lacks(window.answer(), "Goal:", "the answer")


@job("The first version that is named is the file that the agent names to the person.")
async def the_file_the_agent_names(j: Job) -> None:
    name = "tea cards.html"
    j.put("look.sh", "grep '<h1>' *.html\n")
    j.model.will(
        _steps("in_progress"),
        call("fs_write", path=name, content=GOOD),
        call("fs_write", path="notes.md", content="Twelve teas.\n"),
        call("shell", command=LOOK),
        _steps(),
        say(f"Yes, notes.md has them all.\n\nThe cards are in `{name}`.", asked="You marked"),
        call("shell", command=LOOK, asked="Review round 1"),
        say("Goal: met"),
    )
    window = await j.open_chat()
    await window.say("Make cards for the teas in my tea room.", approving=True)
    equal([m["result"] for m in _loop(window, "review_started")], [[name]], "what is ready")


@job("In a review the agent adds a check to its goal, and the goal stays what the person asked.")
async def a_review_adds_a_check(j: Job) -> None:
    less = {"request": "Write a page", "quality": "It opens", "check": "Look at it on a phone"}
    j.model.will(
        *_built(j),
        together(_steps(**less), call("shell", command=LOOK, asked="Review round 1")),
        say("Goal: met", asked="In a review the goal stays as it was."),
    )
    window = await j.open_chat()
    end = await window.say("Make a small website for my tea room.", approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    [changed] = _loop(window, "goal_changed")
    check = f"{GOAL['check']}. {less['check']}"
    equal(changed["goal"], {**GOAL, "check": check}, "the goal after the review")


@job("What the person writes while a review runs can make the goal another one.")
async def the_person_changes_the_goal(j: Job) -> None:
    wish, spanish = "A small website in Spanish", "<h1>Bienvenidos</h1>"
    j.model.will(
        *_built(j),
        together(say("I look. ", wait("the wish")), call("shell", command=LOOK)),
        together(
            _steps(request=wish),
            call("fs_write", path="index.html", content=spanish, asked="In Spanish, please."),
        ),
        call("shell", command=LOOK),
        say("New reply:\nThe page is in Spanish.\n\nGoal: met", asked="Bienvenidos"),
        call("shell", command=LOOK, asked=["Review round 2", CHANGED]),
        say("Goal: met"),
    )
    window = await j.open_chat()
    await window.write("Make a small website for my tea room.")
    await window.approve()  # the first look at the page
    await window.wait("todo_loop", kind="review_started")
    await window.write("In Spanish, please.", steer=True)
    j.model.go_on("the wish")
    end = await window.end(approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    equal(_loop(window, "goal_changed")[-1]["goal"]["request"], wish, "the goal at the end")
