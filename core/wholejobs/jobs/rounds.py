"""The review rounds of a job with several steps: what starts another one."""

from typing import Any

from wholejobs import Job, call, equal, holds, job, say, todo

HOUSE, POND = "Draw the house", "Draw the pond"
CHECK = "test -s page.html"
MET = "Goal: met"


def _review(end: dict[str, Any], rounds: int, window: Any) -> None:
    started = [e for e in window.all("todo_loop") if e["kind"] == "review_started"]
    equal(len(started), rounds, "review rounds")
    equal((end["outcome"], end["needs"]), ("checked", []), "how the turn ended")


@job("What a review round put in and took out again is no change: it starts no other round.")
async def put_in_and_taken_out(j: Job) -> None:
    j.put("page.html", "<p>house</p>\n")
    j.model.will(
        todo((HOUSE, "in_progress"), (POND, "pending"), goal="A page with a house and a pond"),
        call("fs_write", path="page.html", content="<p>house, pond</p>\n"),
        call("shell", command=CHECK),
        todo((HOUSE, "done", "looked"), (POND, "done", "looked"), asked="exit code: 0"),
        say("Yes.\n\nHouse and pond are there.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
        call("fs_edit", path="page.html", old_string="pond", new_string="pond, boat"),
        call("fs_edit", path="page.html", old_string="pond, boat", new_string="pond"),
        say(f"No boat: nobody asked for it.\n\n{MET}"),
    )
    window = await j.open_chat()
    end = await window.say("Draw a house and a pond in page.html.", approving=True)
    _review(end, 1, window)
    equal(j.read("page.html"), "<p>house, pond</p>\n", "the page")


@job("A page built of files in the scratch folder is a change: the next round looks at it.")
async def page_built_from_scratch_files(j: Job) -> None:
    window = await j.open_chat()
    parts = f".tst/scratch/{window.chat}"
    build = f"cat {parts}/house.txt {parts}/pond.txt | python3 {parts}/build.py"
    script = "import sys\nopen('page.html', 'w').write(sys.stdin.read())\n"
    j.model.will(
        todo((HOUSE, "in_progress"), (POND, "pending"), goal="A page with a house and a pond"),
        call("fs_write", path=f"{parts}/build.py", content=script),
        call("fs_write", path=f"{parts}/house.txt", content="house\n"),
        call("fs_write", path=f"{parts}/pond.txt", content="pond\n"),
        call("shell", command=build),
        call("shell", command=CHECK),
        todo((HOUSE, "done", "looked"), (POND, "done", "looked"), asked="exit code: 0"),
        say("Yes.\n\nHouse and pond are there.", asked="You marked"),
        call("fs_write", path=f"{parts}/pond.txt", content="pond, boat\n", asked="Review round 1"),
        call("shell", command=build),
        call("shell", command=CHECK),
        say(f"The pond has a boat now.\n\n{MET}"),
        call("shell", command=CHECK, asked="Review round 2"),
        say(f"Nothing to fix.\n\n{MET}"),
    )
    end = await window.say("Draw a house and a pond in page.html.", approving=True)
    _review(end, 2, window)
    holds(j.read("page.html"), "pond, boat", "the page")
