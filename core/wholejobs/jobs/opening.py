"""A chat is opened and something is said to it in the same moment."""

from wholejobs import Job, equal, job, say

LOST = """After a chat was opened, what its engine writes down before the live part begins never
reaches the window; it sees a hole at the next message and drops the rest. The clock decides,
so two runs can differ in it: 46 of 47 runs of this job, and 17 of 30 when the switch follows a
moment after the opening."""

#: The message that is lost, the switch of the plan, as the job sees it and as the runner does.
SIGNS = (
    "what never reached the window: ['tier_state'] instead of []",
    "window 1 got message 5 (user_turn) of its chat after 3: what lies between never came",
)


@job(
    "A task sent again in plan mode, the moment a chat opens, reaches the window whole.",
    known_fault={sign: " ".join(LOST.split()) for sign in SIGNS},
    by_chance=True,
)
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
    if equal(lost, [], "what never reached the window"):
        plan = [m["plan"] for m in window.all("tier_state")]
        equal(plan[-1:], [True], "the plan switch as the window shows it")
    equal(window.answer(), "Here is what I would do.", "the answer")
