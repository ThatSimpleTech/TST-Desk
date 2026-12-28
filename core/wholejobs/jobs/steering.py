"""What the person writes while the agent is at work."""

from wholejobs import Job, call, equal, job, lacks, say


@job("A message sent now reaches the model in the running turn; one sent to wait, in the next.")
async def message_into_a_running_turn(j: Job) -> None:
    now, later = "Take the red one, please.", "Then tell me a joke."
    j.model.will(
        call("shell", command="uname"),
        say("I took the red one.", asked=["Linux", now]),
        say("Knock, knock.", asked=later),
    )
    window = await j.open_chat()
    await window.write("Take one of them.")
    card = await window.wait("approval_request")
    # The command has not run yet: the agent is in the middle of its turn.
    await window.write(later)
    await window.wait("user_message_accepted")
    await window.write(now, steer=True)
    await window.wait("user_message_accepted")
    await window.approve(card)
    await window.end()
    equal(window.answer(), "I took the red one.", "the answer of the running turn")
    lacks(j.model.calls[1].text, later, "what the model is told in the running turn")
    await window.end()
    equal(window.answer(), "Knock, knock.", "the answer to the message that waited")
    # On the screen each stands where the model heard of it.
    wrote = [m["content"] for m in window.of_chat() if m["type"] == "user_turn"]
    equal(wrote, ["Take one of them.", now, later], "the person's messages in the chat")
