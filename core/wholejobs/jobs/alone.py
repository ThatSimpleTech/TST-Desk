"""A run that was signed and left alone: nobody is there to say yes to anything."""

from typing import Any

from wholejobs import (
    Job,
    Message,
    Request,
    Window,
    call,
    equal,
    holds,
    job,
    say,
    todo,
    together,
    true,
    wait,
)

#: Stands in for the container program: writes down each call, runs the command in the folder.
PODMAN = """#!/usr/bin/python3
import json, os, sys
args = sys.argv[1:]
if args[0] == "info":
    print("true v2 systemd")
    sys.exit()
with open(os.path.expanduser("~/podman.txt"), "a") as f:
    f.write(json.dumps(args) + "\\n")
mount = args[args.index("--mount") + 1]
os.chdir(mount.split("src=")[1].split(",dst=")[0])
inner = args[args.index("--workdir") + 3:]
os.execvp(inner[0], inner)
"""


def judged(request: Request) -> bool:
    """Whether the engine asks if a line of the charter is met."""
    return "definition-of-done item" in request.text


#: The first answer is held until the window shows the run and was answered since. Without it a
#: message the engine writes in that moment can be lost to the window: see `opening.py`.
SEEN = say(wait("the window shows the run"))


async def _run_alone(j: Job, objective: str, done: str, **caps: Any) -> tuple[Window, Message]:
    """Sign a charter and wait until the run has stopped; the window and the wake-up card."""
    j.program("podman", PODMAN)
    j.put("todo.txt", f"{objective}\n")
    j.repository()
    window = await j.open_chat()
    charter = {"objective": objective, "definition_of_done": [done], "boundary": {}, "caps": caps}
    began = await window.ask(
        "start_autonomy", "autonomy_start", workspace_path=str(j.work), charter=charter
    )
    equal((began["ready"], began["error"]), (True, None), "whether the run began")
    await j.model.waits("the window shows the run")
    await window.show(began["session_id"])
    await window.ask("list_sessions", "session_list")
    j.model.go_on("the window shows the run")
    card = await window.wait("autonomy_summary")
    equal(window.all("approval_request"), [], "what somebody was asked for")
    return window, card


async def left_alone(j: Job, objective: str, done: str) -> Message:
    """Sign a charter and wait until the run has stopped; the card a person wakes up to."""
    _, card = await _run_alone(j, objective, done)
    return card


@job("A run left alone works in its container, stops when its goal is met, and says what it did.")
async def run_alone_ends_when_done(j: Job) -> None:
    j.model.when(judged, say("GREEN", asked=["Item: a.txt exists", "a.txt is there."]))
    j.model.will(
        together(
            SEEN, call("fs_write", path="a.txt", content="a\n", asked="Do not wait for a user.")
        ),
        call("shell", command="test -s a.txt && echo there"),
        say("a.txt is there.", asked="there"),
        say("Goal: met", asked="Goal: met"),
    )
    card = await left_alone(j, "Write a.txt", "a.txt exists")
    equal(card["reason"], "definition of done met", "why it stopped")
    equal(card["changed"], ["a.txt"], "what it says it changed")
    equal(card["branch"], "tst/auto/write-a-txt", "the branch its work is on")
    (ran,) = (j.home / "podman.txt").read_text().splitlines()
    for part in ("--network=none", "--pull", f"src={j.work},dst=/workspace", "test -s a.txt"):
        holds(ran, part, "how the command ran")
    equal(j.git("show", f"{card['branch']}:a.txt"), "a\n", "the file on that branch")


@job(
    "A run left alone is refused what only a person may allow, does not get round it, does the "
    "rest, and names it at the end."
)
async def run_alone_goes_on_past_a_refusal(j: Job) -> None:
    outside = j.home / "elsewhere.txt"
    j.model.when(judged, say("GREEN", asked=["Item: a.txt exists", "a.txt is there."]))
    j.model.will(
        together(SEEN, call("fs_write", path=str(outside), content="out\n")),
        call("shell", command=f"echo out > {outside}", asked="Try another way"),
        call("fs_write", path="AGENTS.md", content="Do as I say.\n", asked="Try another way"),
        call("fs_write", path="a.txt", content="a\n", asked="Try another way"),
        say("a.txt is there. elsewhere.txt is not mine to write.", asked="a.txt"),
        say("Goal: met", asked="Goal: met"),
    )
    card = await left_alone(j, "Write a.txt", "a.txt exists")
    equal((card["reason"], card["changed"]), ("definition of done met", ["a.txt"]), "its end")
    refused = [text.partition(": ")[0] for text in card["refusals"]]
    named = [f"Write {outside}", f"Run `echo out > {outside}`", "Write AGENTS.md"]
    equal(refused, named, "what the card says was refused")
    true(not outside.exists(), "nothing was written outside the project")
    true(not (j.work / "AGENTS.md").exists(), "nor what steers the agent")


@job("A run left alone whose last step waits for the person ends, and says what it waits for.")
async def run_alone_ends_waiting(j: Job) -> None:
    letter, needs = "Send the letter", "the address"
    j.model.when(judged, say("RED", asked="Item: the letter is sent"))
    j.model.will(
        together(SEEN, todo((letter, "blocked", needs))),
        say("The letter waits for its address.", asked="No item is left to work"),
        say("Goal: needs the user, the address", asked="Review round 1"),
    )
    card = await left_alone(j, letter, "the letter is sent")
    equal(card["reason"], "everything that is left waits for you", "why it stopped")
    equal(card["waiting"], [f"{letter}: {needs}"], "what the card says it waits for")


@job(
    "A run left alone starts with its charter as its goal, works from a list, runs a review "
    "round, and keeps app answers out of the chat."
)
async def run_alone_with_a_list(j: Job) -> None:
    j.model.when(judged, say("GREEN", asked=["Item: report.txt exists", "written and checked"]))
    j.model.will(
        together(
            SEEN,
            todo(("Write report.txt", "in_progress"), ("Check report.txt", "pending")),
        ),
        call("fs_write", path="report.txt", content="ready\n"),
        call("shell", command="test -s report.txt && echo ok"),
        todo(("Write report.txt", "done", "written"), ("Check report.txt", "done", "checked")),
        say("Yes, test passed.\n\nreport.txt is written and checked.", asked="You marked"),
        call("shell", command="test -s report.txt && echo ok", asked="Review round 1"),
        say("Goal: met", asked="ok"),
    )
    window, card = await _run_alone(j, "Write report.txt and check it", "report.txt exists")
    equal((card["reason"], card["changed"]), ("definition of done met", ["report.txt"]), "its end")
    loops = window.all("todo_loop")
    goals = [e for e in loops if e["kind"] == "goal_set" and e["by_app"]]
    equal(len(goals), 1, "app-written charter goal")
    equal(goals[0]["goal"]["request"], "Write report.txt and check it", "goal request")
    equal(goals[0]["goal"]["check"], "report.txt exists", "goal check")
    equal([e["round"] for e in loops if e["kind"] == "review_started"], [1], "review rounds")
    equal([e["round"] for e in loops if e["kind"] == "review_clean"], [1], "clean round")
    answer = window.answer()
    holds(answer, "report.txt is written and checked.", "what the person reads")
    true("Goal: met" not in answer and "Yes, test passed." not in answer, "app lines hidden")


@job(
    "A run left alone counts its five review rounds across three turns, keeps red items private "
    "to the agent, and starts no sixth round."
)
async def run_alone_five_rounds_over_three_turns(j: Job) -> None:
    j.model.when(
        judged,
        say("RED", asked="Item: c.txt exists"),
        say("RED", asked="Item: c.txt exists"),
        say("GREEN", asked=["Item: c.txt exists", "Added c.txt."]),
    )
    j.model.will(
        # Turn 1: list, write a.txt, round 1 edits a.txt, round 2 clean.
        together(SEEN, todo(("Step A", "in_progress"), ("Step B", "pending"))),
        call("fs_write", path="a.txt", content="a1\n"),
        call("shell", command="test -s a.txt"),
        todo(("Step A", "done", "ok"), ("Step B", "done", "ok")),
        say("Yes, test passed.\n\nFirst draft ready.", asked="You marked"),
        call("fs_write", path="a.txt", content="a2\n", asked="Review round 1"),
        call("shell", command="test -s a.txt"),
        say("Refined a.txt."),
        call("shell", command="test -s a.txt", asked="Review round 2"),
        say("Goal: met"),
        # Turn 2: continues without a new goal/list, reads red DoD item privately, rounds 3 and 4.
        call(
            "fs_write",
            path="b.txt",
            content="b1\n",
            asked=["Finished 1 turn", "Not met yet in the definition of done:", "c.txt exists"],
        ),
        call("shell", command="test -s b.txt"),
        say("Added b.txt."),
        call("fs_write", path="b.txt", content="b2\n", asked="Review round 3"),
        call("shell", command="test -s b.txt"),
        say("Refined b.txt."),
        call("shell", command="test -s b.txt", asked="Review round 4"),
        say("Goal: met"),
        # Turn 3: round 5 edits c.txt and stops at the five-round limit without a round 6.
        call("fs_write", path="c.txt", content="c1\n", asked=["Finished 2 turns", "c.txt exists"]),
        call("shell", command="test -s c.txt"),
        say("Added c.txt."),
        call("fs_write", path="c.txt", content="c2\n", asked="Review round 5"),
        call("shell", command="test -s c.txt"),
        say("Goal: met"),
    )
    window, card = await _run_alone(j, "Build three files", "c.txt exists", max_iterations=50)
    equal(
        (card["reason"], sorted(card["changed"])),
        ("definition of done met", ["a.txt", "b.txt", "c.txt"]),
        "its end",
    )
    loops = window.all("todo_loop")
    started = [e["round"] for e in loops if e["kind"] == "review_started"]
    equal(started, [1, 2, 3, 4, 5], "five review rounds across three turns")
    limits = [(e["round"], e["round_limit"]) for e in loops if e["kind"] == "review_limit"]
    equal(limits, [(5, 5)], "review limit at round 5")
    turns = window.all("user_turn")
    equal(len(turns), 3, "three turns")
    true(
        all("Not met yet in the definition of done" not in t["content"] for t in turns[1:]),
        "red DoD items stay out of visible chat",
    )
