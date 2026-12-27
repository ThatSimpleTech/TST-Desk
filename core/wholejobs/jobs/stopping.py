"""The person stops what is going on."""

from wholejobs import Job, equal, holds, job, say, wait


@job("Stop in the middle of an answer ends the turn, keeps what came, and the chat goes on.")
async def stop_in_an_answer(j: Job) -> None:
    j.model.will(
        say("One. ", "Two. ", wait("in the middle"), "Three."),
        say("I am here.", asked="Are you there?"),
    )
    window = await j.open_chat()
    await window.write("Count to three.")
    await window.sees("Two. ")
    await window.stop()
    end = await window.end()
    equal(end["error_code"], "stopped", "how the turn ended")
    equal(window.answer(), "One. Two. ", "the answer after Stop")
    end = await window.say("Are you there?")
    equal(end["error_code"], None, "how the next turn ended")
    equal(window.answer(), "I am here.", "the next answer")
    holds(j.model.calls[-1].text, "One. Two.", "what the model gets of the stopped answer")
