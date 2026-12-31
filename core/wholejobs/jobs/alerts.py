"""A paired phone in a pocket: what rings there, and an answer that is given on the alert."""

from typing import Any

from wholejobs import (
    WOKEN,
    Job,
    Message,
    Request,
    Way,
    Window,
    call,
    ending,
    equal,
    holds,
    job,
    refuse,
    say,
    todo,
    wait,
)
from wholejobs.jobs.alone import PODMAN

STEP = "Copy the plan"
CHECK = "diff plan.txt first.txt"
ROUNDS = 10
QUESTION = {"question": "Which name?", "options": [{"label": "red"}, {"label": "blue"}]}


async def _pocket(j: Job, window: Window) -> Window:
    """A phone that was paired, had its alerts switched on and is put away: only that line."""
    phone = await j.phone(window)
    await phone.leave()
    way = Way(port=phone.way.port, host=phone.way.host, token=phone.way.token)
    line = await j.line(way)
    equal(await _hello(line), [], "the alerts that were open before the first")
    return line


async def _hello(line: Window) -> list[Message]:
    """The phone's line says who it is; the alerts it is told on the way."""
    await line.send("hello", token=line.way.token, version=1, features=["alerts"])
    equal((await line.wait("hello_ack"))["alerts"], True, "whether the engine sends alerts")
    return [Message(each) for each in (await line.wait("alerts"))["alerts"]]


def _rang(line: Window) -> list[tuple[str, str]]:
    return [(each["kind"], each["title"]) for each in line.all("alert")]


@job(
    "A question on the phone's alert is answered there, and the job goes on; a second answer "
    "changes nothing.",
    may_swap=WOKEN,
)
async def answered_from_the_pocket(j: Job) -> None:
    j.put("plan.txt", "a plan\n")
    j.model.will(
        todo((STEP, "in_progress"), goal="A copy of the plan"),
        call("shell", command="cp plan.txt first.txt"),
        call("shell", command=CHECK, asked="exit code: 0"),
        *ending(STEP, CHECK, "Copied."),
        call("ask_user", questions=[QUESTION]),
        say("Red it is.", asked="red"),
    )
    window = await j.open_chat()
    line = await _pocket(j, window)
    await window.write("Copy the plan.")
    card = await window.wait("approval_request")
    alert = await line.wait("alert")
    told = (alert["kind"], alert["title"], alert["can_approve"], alert["can_deny"])
    equal(told, ("needs_you", "Approve?", True, True), "the alert on the phone")
    holds(alert["text"], "cp plan.txt first.txt", "its text")
    equal(alert["tool_call_id"], card["tool_call_id"], "the question the alert is about")
    equal(sorted(j.files()), ["plan.txt"], "the files before the person said yes")

    press: dict[str, Any] = {"session_id": alert["session_id"]}
    press["tool_call_id"] = alert["tool_call_id"]
    await line.send("approve", **press)
    over = await line.wait("alert_over", id=alert["id"])
    equal((over["how"], over["text"]), ("approved", "Approved on Phone."), "how the alert ended")
    # The agent's own check of its work asks for leave as well, twice.
    while (last := await line.wait("alert"))["can_approve"]:
        again = {"session_id": last["session_id"], "tool_call_id": last["tool_call_id"]}
        await line.send("approve", **again)
    await window.end()
    equal(j.read("first.txt"), "a plan\n", "the copy")
    equal((last["kind"], last["title"]), ("ended", "Done"), "the alert at the end")
    # Pressed twice, or pressed on a line that was slow: the second one is told so, and no more.
    await line.send("deny", **press)
    equal((await line.wait("error"))["code"], "no_pending_approval", "the answer to a second press")
    equal(j.read("first.txt"), "a plan\n", "the copy after the second press")

    # The next question finds the phone without a network, and is answered at the computer.
    await window.write("Give it a name.")
    alert = await line.wait("alert")
    told = (alert["title"], alert["text"], alert["can_approve"], alert["can_deny"])
    equal(told, ("Question from the agent", "Which name?", False, False), "the second alert")
    await line.vanish()
    await window.choose("red")
    await window.end()
    await line.connect()
    (still,) = await _hello(line)
    (over,) = [each for each in line.all("alert_over") if each["id"] == alert["id"]]
    equal((over["how"], over["text"]), ("over", "Answered."), "how the phone hears that")
    equal((still["kind"], still["tool_call_id"]), ("ended", None), "what is open when it is back")
    if still["title"] == "Done":
        # The list was ready before the alert about this turn's end, which then comes by itself.
        still = await line.wait("alert")
        equal((still["kind"], still["tool_call_id"]), ("ended", None), "the alert that comes then")
    equal(still["title"], "Turn complete", "how the turn with the question ended")
    await line.send("alert_seen", ids=[still["id"]])
    await line.leave()
    await line.connect()
    equal(await _hello(line), [], "the alerts after the phone has shown the last one")


@job("A turn that ends while a build runs rings nobody. The one that the build's end begins rings.")
async def a_wait_that_goes_on_does_not_ring(j: Job) -> None:
    def rang() -> list[tuple[str, str]]:
        return [one for one in _rang(line) if one[1] != "Approve?"]

    build = "while [ ! -e go ]; do sleep 0.1; done; [ -e none ]"
    waits = "Goal: waiting, the build is running."
    j.model.will(
        call("shell", command=build, timeout_secs=1),
        todo((STEP, "done", "it is there"), goal="It is built", asked="still running after 1s"),
        say("Yes, it is there.\n\nI look at it once it is built.", asked="You marked"),
        *[say(waits, asked="of these lines")] * 2,
    )
    window = await j.open_chat()
    line = await _pocket(j, window)
    end = await window.say("Build it.", approving=True)
    equal((end["card"]["state"], end["card"]["wakes"]), ("waiting", True), "the card")
    equal(rang(), [], "what rang for it")
    j.model.will(
        say("The build failed.", asked="exited with code 1"),
        say("Goal: met", asked="These steps are blocked"),
    )
    j.put("go", "")
    await window.end()
    await line.until(lambda: rang() or None, "alert once the woken turn has ended")
    equal(rang(), [("ended", "Done, not checked")], "what rang for the woken turn")


@job("Ten rounds of a run left alone ring once, at its end, and one that failed rings once.")
async def rounds_do_not_ring(j: Job) -> None:
    def judged(item: str) -> Any:
        def fits(request: Request) -> bool:
            return "definition-of-done item" in request.text and f"Item: {item}" in request.text

        return fits

    j.model.when(judged("a.txt exists"), say("GREEN"), always=True)
    j.model.when(judged("b.txt exists"), say("RED"), always=True)
    guardian = say("YES\nNO\nYES", asked="intent guardian")  # it serves, no drift, it moves
    j.model.when(lambda request: "intent guardian" in request.text, guardian, always=True)
    j.model.will(say(wait("the phone is there"), "Round 1."))
    j.model.will(*(say(f"Round {n}.") for n in range(2, ROUNDS + 1)))
    j.program("podman", PODMAN)
    j.put("a.txt", "a\n")
    j.repository()
    window = await j.open_chat()
    line = await _pocket(j, window)

    async def left_alone(objective: str) -> str:
        charter = {
            "objective": objective,
            "definition_of_done": ["a.txt exists", "b.txt exists"],
            "boundary": {},
            "caps": {"max_iterations": ROUNDS},
            "stop_conditions": ["no progress in 20 rounds"],
        }
        began = await window.ask(
            "start_autonomy", "autonomy_start", workspace_path=str(j.work), charter=charter
        )
        equal((began["ready"], began["error"]), (True, None), "whether the run began")
        return str(began["session_id"])

    await left_alone("Write b.txt")
    j.model.go_on("the phone is there")
    await line.wait("alert", seconds=60)
    equal(_rang(line), [("needs_you", "Unattended run stopped")], "what rang for ten rounds")

    j.model.will(refuse(402, "Balance too low."))
    await left_alone("Write b.txt again")
    await line.wait("alert", seconds=60)
    equal(_rang(line)[1:], [("failed", "Turn failed")], "what rang for the round that failed")
