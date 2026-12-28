"""The person chooses another model for a chat."""

from wholejobs import KEY, WOKEN, Job, Window, call, equal, holds, job, say


async def _to_the_second(window: Window) -> None:
    """Choose the second model for the chat the window shows."""
    await window.ask(
        "switch_preset",
        "tier_state",
        lambda m: m["session_id"] == window.chat and m["preset"] == "second",
        name="second",
        session_id=window.chat,
    )


@job(
    "A chat answers with the model that was chosen for it, and other chats keep theirs.",
    may_swap=WOKEN,
)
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
    await _to_the_second(window)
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


@job("A chat that is begun with a chosen model answers with it; the next one with the usual one.")
async def chat_begins_with_its_model(j: Job) -> None:
    second = await j.another_model()
    second.models[0]["id"] = "second-1"
    j.model.will(say("I am the usual one."))
    second.will(say("I am the second."), say("The second again."))
    window = await j.window()
    await window.add_model(KEY, second, "Second")
    await window.add_model(KEY)  # the last one is the usual one from now on
    chosen: tuple[tuple[str, dict[str, str], str], ...] = (
        ("open_workspace", {"path": str(j.work), "preset": "second"}, "I am the second."),
        ("new_session", {"preset": "second"}, "The second again."),
        ("new_session", {}, "I am the usual one."),
    )
    for kind, fields, answer in chosen:
        here = {"session_id": window.chat} if kind == "new_session" else {}
        state = await window.ask(kind, "session_state", **here, **fields)
        await window.show(state["session_id"])
        await window.say("Who are you?")
        equal(window.answer(), answer, f"the answer after {kind} with {fields.get('preset')}")


@job("Once the list of harmless commands is off, they ask: in a new chat, and in one that moves.")
async def list_that_is_off_asks(j: Job) -> None:
    j.put("plan.txt", "a plan\n")
    second = await j.another_model()
    second.models[0]["id"] = "second-1"
    look = call("shell", command="cat plan.txt")
    j.model.will(look, say("A plan."), look, say("Still a plan."))
    second.will(look, say("The same plan."))
    window = await j.window()
    await window.add_model(KEY, second, "Second")
    await window.add_model(KEY)
    await window.open_project()
    await window.show(window.chat)
    first = window.chat
    await window.say("What does the plan say?")
    equal(window.all("approval_request"), [], "what was asked while the list was on")
    path = ["shell", "read_only", "enabled"]
    await window.ask("set_config_value", "config_editor", path=path, value=False)
    await window.new_chat()
    await window.write("And now?")
    await window.approve(await window.wait("approval_request"))
    await window.end(approving=True)
    equal(window.answer(), "Still a plan.", "the answer in a new chat")
    await window.show(first)
    await _to_the_second(window)
    await window.write("What does it say now?")
    await window.approve(await window.wait("approval_request"))
    await window.end(approving=True)
    equal(window.answer(), "The same plan.", "the answer after the change of the model")
