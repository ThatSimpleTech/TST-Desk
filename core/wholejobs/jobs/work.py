"""A piece of work from the request to the end of its turn, with the settings as shipped."""

from wholejobs import Job, call, equal, holds, job, say, todo

STEP = "Change notes.txt"
CHECK = "diff notes.txt wanted.txt"


@job("A small piece of work with a goal, a list, an edit, a check and a review ends as done.")
async def small_work_ends_done(j: Job) -> None:
    j.put("notes.txt", "hello\n")
    j.put("wanted.txt", "hello world\n")
    j.model.will(
        call("fs_read", path="notes.txt", asked="Make notes.txt like wanted.txt"),
        todo((STEP, "in_progress"), goal="notes.txt says hello world", asked="1: hello"),
        call("fs_edit", path="notes.txt", old_string="hello", new_string="hello world"),
        call("shell", command=CHECK, asked="replaced 1 occurrence"),
        todo((STEP, "done", "diff finds nothing"), asked="exit code: 0"),
        say("Yes, the diff.\n\nnotes.txt says ", "hello world now.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: met", asked="exit code: 0"),
    )
    window = await j.open_chat()
    end = await window.say("Make notes.txt like wanted.txt.", approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    equal(end["needs"], [], "what is left for the person")
    equal(j.read("notes.txt"), "hello world\n", "notes.txt")
    holds(window.answer(), "notes.txt says hello world now.", "the answer")
    equal(len(j.model.calls), 8, "calls to the model")
