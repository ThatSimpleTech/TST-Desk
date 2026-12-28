"""A chat is opened and something is said to it in the same moment."""

from wholejobs import Job, equal, job, say


@job("A task sent again in plan mode, the moment a chat opens, reaches the window whole.")
async def plan_switch_at_opening(j: Job) -> None:
    j.model.will(say("Here is what I would do.", asked="Plan mode is on"))
    window = await j.window()
    await window.add_model()
    await window.open_project()
    # What the window sends when the line is back and a planned task was never confirmed:
    # it opens the chat, switches the plan on and sends the task, without a wait between.
    await window.send("attach", session_id=window.chat, from_seq=1)
    await window.send("set_plan", session_id=window.chat, on=True)
    end = await window.say("Plan a small cookbook.")
    equal(end["failed"], False, "whether the turn failed")
    # Another window opens the chat when all is quiet, and so gets all of it.
    other = await j.window()
    await other.show(window.chat)
    came = {m["seq"] for m in window.of_chat()}
    lost = [m["type"] for m in other.of_chat() if m["seq"] not in came]
    equal(lost, [], "what never reached the window")
    plan = [m["plan"] for m in window.all("tier_state")]
    equal(plan[-1:], [True], "the plan switch as the window shows it")
    equal(window.answer(), "Here is what I would do.", "the answer")
