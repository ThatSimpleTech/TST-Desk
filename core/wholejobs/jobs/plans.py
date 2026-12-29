"""A plan first: nothing is changed before the person agreed, and then it is carried out."""

from wholejobs import Job, Message, Window, call, equal, job, reviewed, say, todo

CHECK = "sh check.sh"
LINKED = "grep -q pancakes.html index.html && test -s pancakes.html && echo linked\n"
PLAN = "# Cookbook\n1. Write pancakes.html\n2. Write index.html with a link to it"
PAGE, FRONT = "Write pancakes.html", "Write index.html"


async def planning(j: Job) -> Window:
    """A chat whose plan switch is on."""
    window = await j.open_chat()
    # Without a pause the answer to a switch can be lost: see opening.py.
    await window.ask("list_sessions", "session_list")
    await window.ask(
        "set_plan", "tier_state", lambda m: bool(m["plan"]), session_id=window.chat, on=True
    )
    return window


async def decide(window: Window, card: Message, decision: str, **more: str) -> None:
    """Answer the plan on this card."""
    which = {"session_id": window.chat, "tool_call_id": card["tool_call_id"]}
    await window.send("review_plan", decision=decision, **which, **more)


@job("An approved plan is carried out to its end by a model that still waits to be told to begin.")
async def approved_plan_is_carried_out(j: Job) -> None:
    j.put("check.sh", LINKED)
    waits = "waits for the user's approval"
    j.model.will(
        call("exit_plan_mode", plan=PLAN, asked="Plan mode is on"),
        todo((PAGE, "blocked", waits), (FRONT, "blocked", waits), goal="A small cookbook"),
        say("The plan is ready. Tell me when I may begin."),
        say("Goal: needs the user, the approval", asked=["Review round 1", "Write pancakes.html"]),
        call("fs_write", path="pancakes.html", content="Flour\n", asked="is their go-ahead"),
        call("fs_write", path="index.html", content="<a href=pancakes.html>\n"),
        call("shell", command=CHECK),
        todo((PAGE, "done", "linked"), (FRONT, "done", "linked"), asked="exit code: 0"),
        say("Yes, check.sh passed.\n\nThe cookbook is there.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round"),
        say("Goal: met", asked="exit code: 0"),
    )
    window = await planning(j)
    await window.write("Make a small cookbook of my recipe. Make me a plan first.")
    card = await window.wait("plan_review")
    equal(card["plan"], PLAN, "the plan the person reads")
    equal(sorted(j.files()), ["check.sh"], "the files before the person agreed")
    await decide(window, card, "approve")
    end = await window.end(approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    equal(sorted(j.files()), ["check.sh", "index.html", "pancakes.html"], "the files at the end")
    equal([m["open"] for m in window.all("plan_pinned")][-1], False, "whether the plan is open")


@job("A plan that is sent back comes again, and the one the person changed is carried out.")
async def changed_plan_is_the_one_that_counts(j: Job) -> None:
    j.put("check.sh", "test -s pancakes.html && echo there\n")
    more = "Two recipes, please."
    better, mine = f"{PLAN}\n3. Write waffles.html", f"1. {PAGE}\n2. Nothing else"
    j.model.will(
        # It must not begin before the person agreed.
        call("fs_write", path="pancakes.html", content="Too early\n", asked="Plan mode is on"),
        call("exit_plan_mode", plan=PLAN, asked="Refused: plan mode is on"),
        call("exit_plan_mode", plan=better, asked=more),
        todo((PAGE, "in_progress"), goal="One page", asked=["edited and approved", mine]),
        call("fs_write", path="pancakes.html", content="Flour\n"),
        call("shell", command=CHECK),
        *reviewed(PAGE, CHECK, "The page is there."),
    )
    window = await planning(j)
    await window.write("Make a small cookbook. Make me a plan first.")
    card = await window.wait("plan_review")
    equal(sorted(j.files()), ["check.sh"], "the files before the person agreed")
    await decide(window, card, "reject", feedback=more)
    card = await window.wait("plan_review")
    equal(card["plan"], better, "the second plan the person reads")
    await decide(window, card, "approve", plan=mine)
    end = await window.end(approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    equal(window.all("plan_pinned")[-1]["plan"], mine, "the plan the window shows")
    equal(j.read("pancakes.html"), "Flour\n", "the page")
