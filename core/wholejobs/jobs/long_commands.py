"""A command that takes long: seen while it runs, and stopped for good."""

import asyncio

from wholejobs import Job, call, equal, job, say, todo

#: Runs until there is a file called go; looks for it ten times a second.
SLOW = "echo started; while [ ! -e go ]; do sleep 0.1; done; echo finished"


@job("What a long command says is seen while it runs, and after Stop nothing of it goes on.")
async def long_command(j: Job) -> None:
    j.model.will(
        call("shell", command=SLOW),
        say("It is done.", asked="finished"),
        todo(("Run it", "in_progress"), goal="It ran again"),
        call("shell", command=f"{SLOW}; echo late > late.txt"),
        say("You stopped it.", asked="What happened?"),
        say("Not asked for", asked="still has open work"),
    )
    window = await j.open_chat()
    await window.write("Run the slow thing.")
    await window.approve()
    first = await window.wait("shell_output")
    equal(first["chunk"], "started\n", "what is seen while it runs")
    go = j.put("go", "")
    await window.end()
    equal(window.answer(), "It is done.", "the answer")
    said = "".join(m["chunk"] for m in window.all("shell_output"))
    equal(said, "started\nfinished\n", "all the command said")
    go.unlink()
    await window.write("Again, and write late.txt after it.")
    await window.approve()
    await window.wait("shell_output")
    await window.stop()
    end = await window.end()
    equal(end["error_code"], "stopped", "how the turn ended")
    # What the command waits for comes now.
    j.put("go", "")
    await window.say("What happened?")
    equal(window.answer(), "You stopped it.", "the next answer")
    await asyncio.sleep(0.5)
    equal(sorted(j.files()), ["go"], "the files")
