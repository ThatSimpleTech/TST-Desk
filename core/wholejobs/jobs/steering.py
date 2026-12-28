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
    first = "Take one of them."
    window = await j.open_chat()
    await window.write(first)
    card = await window.wait("approval_request")
    # The command has not run yet: the agent is in the middle of its turn.
    await window.write(later)
    await window.wait("user_message_accepted")
    await window.write(now, steer=True)
    await window.wait("user_message_accepted")
    await window.approve(card)
    await window.end()
    await window.end()
    lacks(j.model.calls[1].text, later, "what the model is told in the running turn")
    # On the screen each stands where the model heard of it.
    turns = [([first, now], "I took the red one."), ([later], "Knock, knock.")]
    equal(window.turns(), turns, "the turns of the chat")
