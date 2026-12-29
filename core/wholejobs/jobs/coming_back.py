"""Windows that go and come back, and an engine that ends in the middle of things."""

from wholejobs import Job, equal, holds, job, say, wait


@job("A window that leaves in the middle of an answer and comes back has every word once.")
async def window_leaves_and_comes_back(j: Job) -> None:
    j.model.will(say("One. ", "Two. ", wait("it is away"), "Three. ", wait("it is back"), "Four."))
    window = await j.open_chat()
    await window.write("Count to four.")
    await window.sees("Two. ")
    await window.leave()
    j.model.go_on("it is away")
    await j.saved("Three. ")
    await window.come_back()
    # When this is answered the window follows the chat again, so what is said then is news in
    # every run.
    await window.ask("list_sessions", "session_list")
    j.model.go_on("it is back")
    await window.end()
    equal(window.answer(), "One. Two. Three. Four.", "the answer")
    fresh = await j.window()
    await fresh.show(window.chat)
    equal(fresh.answer(), "One. Two. Three. Four.", "the answer in a new window")


@job(
    "After a hard stop in the middle of an answer the chat is there again and gives it whole.",
    may_swap={
        "cost_update": "A chat that is loaded again tells what it has cost so far, while the "
        "engine goes on with the turn that was cut off. Either can come first."
    },
)
async def hard_stop_and_restart(j: Job) -> None:
    j.model.will(
        say("First answer."),
        say("One. ", "Two. ", wait("in the middle"), "Three."),
        say("One. Two. Three.", asked="Count to three."),
        say("I am here.", asked="Are you there?"),
    )
    window = await j.open_chat()
    await window.say("First question.")
    await window.write("Count to three.")
    await window.sees("Two. ")
    await j.saved("Two. ")
    await j.engine.kill()
    await j.start()
    await window.come_back()
    equal((await window.end())["failed"], False, "how the turn ended, and nobody pressed anything")
    equal(window.answer(), "One. Two. Three.", "the answer after the restart")
    await window.say("Are you there?")
    equal(window.answer(), "I am here.", "the next answer")
    for text in ("First question.", "First answer.", "Count to three."):
        holds(j.model.calls[-1].text, text, "what the model still knows")
