"""A model's server that goes away in the middle of an answer and comes back."""

import asyncio

from wholejobs import Job, call, equal, holds, job, say, wait

from .windows import hears_that_the_line_is_there


@job(
    "When the model's server goes away, the chat says so, waits, and goes on by itself. A phone "
    "that looks on hears all the while that its line is there.",
    limit=240,
    long=True,
)
async def server_goes_and_comes_back(j: Job) -> None:
    j.put("in.csv", "day,visitors\nmon,50\n")
    j.model.will(
        call("fs_read", path="in.csv"),
        say("On Monday ", wait("the server goes"), "never said"),
        say("On Monday there were 50."),
    )
    window = await j.open_chat()
    phone = await j.phone(window)
    await phone.show(window.chat)
    pings = asyncio.create_task(hears_that_the_line_is_there(phone))
    await window.write("How many visitors came on Monday?")
    await window.sees("On Monday ")
    await j.model.stop()
    # The usual five tries are made first, for some 35 s; then the chat says that it waits.
    told = await window.wait("provider_retry", fits=lambda m: m["waiting"], seconds=90)
    holds(told["waiting"]["failure"], "Failed to connect", "what the person reads")
    await j.model.start()
    # Nobody does anything: the engine looks again after half a minute.
    end = await window.end(90)
    equal(end["failed"], False, "whether the turn failed")
    equal(window.answer(), "On Monday there were 50.", "the answer")
    holds(j.model.calls[-1].text, "mon,50", "what the model still knows of the file")
    await phone.end()
    equal(phone.answer(), "On Monday there were 50.", "the answer on the phone")
    await pings
