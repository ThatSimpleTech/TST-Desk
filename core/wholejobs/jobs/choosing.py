"""The person chooses another model for a chat."""

from wholejobs import KEY, Job, equal, holds, job, say


@job("A chat answers with the model that was chosen for it, and other chats keep theirs.")
async def chat_changes_its_model(j: Job) -> None:
    second = await j.another_model()
    second.models[0]["id"] = "second-1"
    j.model.will(say("One."), say("I am the first, too."))
    second.will(
        say("I am the second.", asked="Who are you now?"), say("The second.", asked="And here?")
    )
    window = await j.window()
    # The model that was added last is the one new chats use.
    await window.add_model(KEY, second, "Second")
    await window.add_model(KEY)
    await window.open_project()
    await window.show(window.chat)
    first = window.chat
    await window.say("Count to one.")
    await window.ask("switch_preset", "tier_state", name="second", session_id=first)
    await window.say("Who are you now?")
    equal(window.answer(), "I am the second.", "the answer after the change")
    slugs = [m["model"] for m in window.all("assistant_model")]
    equal(slugs, ["stand-in-1", "second-1"], "the model the chat names at each answer")
    holds(second.calls[-1].text, "Count to one.", "what the new model knows of the chat")
    # A new chat is not touched by it, and neither is the change by a restart.
    await window.new_chat()
    await window.say("Who are you?")
    equal(window.answer(), "I am the first, too.", "the answer in a new chat")
    await j.engine.end()
    await window.closed()
    await j.start_again(window)
    await window.show(first)
    await window.say("And here?")
    equal(window.answer(), "The second.", "the answer after a restart")
