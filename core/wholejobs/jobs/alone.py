"""A run that was signed and left alone: nobody is there to say yes to anything."""

import subprocess

from wholejobs import (
    Job,
    Message,
    Request,
    call,
    equal,
    holds,
    job,
    say,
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


def git(j: Job, *words: str) -> str:
    """What git says in the project's folder."""
    whole = ("git", "-c", "init.defaultBranch=main", *words)
    return subprocess.run(whole, cwd=j.work, check=True, capture_output=True, text=True).stdout


def judged(request: Request) -> bool:
    """Whether the engine asks if a line of the charter is met."""
    return "definition-of-done item" in request.text


#: The first answer is held until the window shows the run and was answered since. Without it a
#: message the engine writes in that moment can be lost to the window: see `opening.py`.
SEEN = say(wait("the window shows the run"))


async def left_alone(j: Job, objective: str, done: str) -> Message:
    """Sign a charter and wait until the run has stopped; the card a person wakes up to."""
    j.program("podman", PODMAN)
    j.put("todo.txt", f"{objective}\n")
    # Git's own files hold times, packed: they lie outside the recorded folder.
    git(j, "init", "-q", f"--separate-git-dir={j.home / 'work.git'}")
    git(j, "config", "user.name", "Person")
    git(j, "config", "user.email", "person@example.com")
    git(j, "add", ".")
    git(j, "commit", "-qm", "first")
    window = await j.open_chat()
    charter = {"objective": objective, "definition_of_done": [done], "boundary": {}, "caps": {}}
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
    )
    card = await left_alone(j, "Write a.txt", "a.txt exists")
    equal(card["reason"], "definition of done met", "why it stopped")
    equal(card["changed"], ["a.txt"], "what it says it changed")
    equal(card["branch"], "tst/auto/write-a-txt", "the branch its work is on")
    (ran,) = (j.home / "podman.txt").read_text().splitlines()
    for part in ("--network=none", "--pull", f"src={j.work},dst=/workspace", "test -s a.txt"):
        holds(ran, part, "how the command ran")
    equal(git(j, "show", f"{card['branch']}:a.txt"), "a\n", "the file on that branch")


@job("A run left alone stops at what only a person may allow, and does not do it.")
async def run_alone_stops_at_the_border(j: Job) -> None:
    outside = j.home / "elsewhere.txt"
    j.model.will(together(SEEN, call("fs_write", path=str(outside), content="out\n")))
    card = await left_alone(j, "Write elsewhere.txt", "elsewhere.txt exists")
    equal(card["reason"], "Class C decision — autonomy stops", "why it stopped")
    refused = [f"path outside the workspace: {outside}"]
    equal((card["refusals"], card["changed"]), (refused, []), "what the card tells")
    true(not outside.exists(), "nothing was written outside the project")
