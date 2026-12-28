"""Work that gets stuck: a stronger model is asked, and a check that fails is never hidden."""

from wholejobs import Job, Request, call, equal, holds, job, say, todo

STEP = "Fix the total"
CHECK = "sh check.sh"
CHECK_SH = "grep -q 'total=30' bill.txt && echo right || { echo wrong; exit 1; }\n"
PLEASE = "check.sh says my bill is wrong. Fix bill.txt."


def strong(request: Request) -> bool:
    """Whether the request is for the stronger model."""
    return request.model == "strong-1"


@job("A stuck job asks the stronger model once for advice and gets to a good end with it.")
async def stuck_job_asks_the_stronger_model(j: Job) -> None:
    j.put("check.sh", CHECK_SH)
    j.put("bill.txt", "total=10\n")
    j.model.models.append({"id": "strong-1", "object": "model", "context_length": 200_000})
    advice = "The tax is missing: the total has to be 30."
    j.model.when(strong, say(advice, asked=[PLEASE, "Failed: `sh check.sh`"]))
    j.model.will(
        call("fs_read", path="bill.txt"),
        todo((STEP, "in_progress"), goal="check.sh passes"),
        call("fs_edit", path="bill.txt", old_string="total=10", new_string="total=20"),
        call("shell", command=CHECK),
        todo((STEP, "blocked", "the check still fails"), asked="wrong"),
        say("I could not get check.sh to pass."),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: needs the user, the right total", asked="wrong"),
        call("fs_edit", path="bill.txt", old_string="=20", new_string="=30", asked=advice),
        call("shell", command=CHECK),
        todo((STEP, "done", "check.sh passed"), asked="right"),
        say("Yes, check.sh passed.\n\nThe tax is in the total now.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round"),
        say("Goal: met", asked="exit code: 0"),
    )
    window = await j.window()
    await window.add_model()
    # A team, as Settings makes one: the brain gets a model of its own, the other does the work.
    team = {"preset": "stand-in", "tier": "brain"}
    await window.ask("split_shared_role", "setup_state", **team)
    await window.ask("set_tier_slug", "setup_state", slug="strong-1", **team)
    await window.open_project()
    await window.show(window.chat)
    # Without a pause the answer to a switch can be lost: see opening.py.
    await window.ask("list_sessions", "session_list")
    await window.send("set_tier", session_id=window.chat, tier="worker")
    await window.wait("tier_switched", tier="worker")
    end = await window.say(PLEASE, approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    equal(j.read("bill.txt"), "total=30\n", "the bill")
    given = [m for m in window.all("todo_loop") if m["kind"] == "advice_given"]
    told = [(m["model"], m["advice"]) for m in given]
    equal(told, [("strong-1", advice)], "the advice the person sees in the chat")
    equal(sum(strong(r) for r in j.model.calls), 1, "how often the stronger model was asked")


@job("A check that fails to the end is named, also when the model says that the goal is met.")
async def failing_check_is_named(j: Job) -> None:
    j.put("check.sh", CHECK_SH)
    j.put("bill.txt", "total=10\n")
    j.model.will(
        call("fs_read", path="bill.txt"),
        todo((STEP, "in_progress"), goal="check.sh passes"),
        call("fs_edit", path="bill.txt", old_string="total=10", new_string="total=20"),
        call("shell", command=CHECK),
        todo((STEP, "done", "it is right"), asked="wrong"),
        say("Yes, it is right.\n\nThe bill is right now.", asked="You marked"),
        say("Goal: met", asked=f"Reopened: {STEP}"),
        say("Goal: met", asked="steps are open that the app opened again"),
        say("Goal: met", asked="Review round 1"),
        say("Goal: met", asked="exited with code 1"),
    )
    window = await j.open_chat()
    end = await window.say(PLEASE, approving=True)
    equal(end["outcome"], "needs_you", "how the turn ended")
    failed = {"kind": "check", "text": CHECK, "reason": "exited with code 1"}
    equal(end["needs"][0], failed, "the check that is named")
    equal([n["text"] for n in end["needs"][1:]], [STEP], "the step that is left")
    holds(j.read("bill.txt"), "total=20", "the bill")
