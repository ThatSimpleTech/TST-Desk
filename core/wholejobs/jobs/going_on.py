"""The person stops work and lets it go on, in the words people use for that."""

from wholejobs import Job, call, equal, holds, job, say, todo, wait

ONE, TWO = "Write a.txt", "Write b.txt"
CHECK = "sh check.sh"


@job("Work that was stopped with a step open is done to its end after a plain 'continue'.")
async def stopped_work_goes_on(j: Job) -> None:
    j.put("check.sh", "test -s a.txt && test -s b.txt && echo both\n")
    j.model.will(
        todo((ONE, "in_progress"), (TWO, "pending"), goal="Two files"),
        call("fs_write", path="a.txt", content="a\n"),
        say("Now the second", wait("the person stops")),
        # The model takes "continue" for small talk; the engine sends it to the open steps.
        say("I am ready.", asked="continue"),
        call("fs_write", path="b.txt", content="b\n", asked=TWO),
        call("shell", command=CHECK),
        todo((ONE, "done", "both"), (TWO, "done", "both"), asked="exit code: 0"),
        say("Yes, check.sh passed.\n\nBoth files are there.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: met", asked="exit code: 0"),
    )
    window = await j.open_chat()
    await window.write("Write a.txt and b.txt.")
    await window.sees("Now the second")
    await window.stop()
    end = await window.end()
    equal(end["error_code"], "stopped", "how the stopped turn ended")
    equal(sorted(j.files()), ["a.txt", "check.sh"], "the files after Stop")
    earlier = len(window.all("todo_loop"))
    end = await window.say("continue", approving=True)
    # Any other word would be asked about first: does it want the open steps at all?
    told = window.all("todo_loop")[earlier]
    equal((told["kind"], told["open_items"]), ("sent_back", 2), "what 'continue' does first")
    equal(end["outcome"], "checked", "how the turn ended")
    equal(sorted(j.files()), ["a.txt", "b.txt", "check.sh"], "the files at the end")
    holds(window.answer(), "Both files are there.", "the answer")
