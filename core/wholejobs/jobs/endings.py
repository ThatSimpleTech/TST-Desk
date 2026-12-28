"""How a turn ends: nothing is left undone in silence, and what is left is named."""

from wholejobs import Job, call, equal, holds, job, say, todo

TOURS, GEAR = "Write tours.md", "Write gear.md"
CHECK = "sh check.sh"


@job("A model that stops while a step of its list is open is sent back and does the rest.")
async def open_step_is_finished(j: Job) -> None:
    j.put("check.sh", "test -s tours.md && test -s gear.md && echo both\n")
    j.model.will(
        todo((TOURS, "in_progress"), (GEAR, "pending"), goal="Two pages", asked="hiking club"),
        call("fs_write", path="tours.md", content="Five tours\n"),
        call("fs_read", path="tours.md"),
        todo((TOURS, "done", "read it"), (GEAR, "in_progress")),
        # Here it stops with half of the work, and says what it would do next.
        say("Yes, I read it.\n\ntours.md is there. I will write gear.md next.", asked="You marked"),
        call("fs_write", path="gear.md", content="Boots\n", asked=f"Next: 2. {GEAR}"),
        call("shell", command=CHECK),
        todo((TOURS, "done", "read it"), (GEAR, "done", "check.sh passed"), asked="both"),
        say("Yes, check.sh passed.\n\nBoth pages are there.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: met", asked="exit code: 0"),
    )
    window = await j.open_chat()
    end = await window.say("Write tours.md and gear.md for our hiking club.", approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    equal(end["needs"], [], "what is left")
    equal(j.read("tours.md"), "Five tours\n", "the first page")
    equal(j.read("gear.md"), "Boots\n", "the second page")
    equal(len(window.all("turn_complete")), 1, "the turns the person saw end")
    holds(window.answer(), "Both pages are there.", "the answer")


@job("A step the model leaves out of its next list stays on it, and is done before the end.")
async def step_left_out_is_done(j: Job) -> None:
    j.put("check.sh", "test -s tours.md && test -s gear.md && echo both\n")
    j.model.will(
        todo((TOURS, "in_progress"), (GEAR, "pending"), goal="Two pages"),
        call("fs_write", path="tours.md", content="Five tours\n"),
        call("fs_read", path="tours.md"),
        # The second page has gone from the list, and the model ends as if there never was one.
        todo((TOURS, "done", "read it")),
        say("Yes, I read it.\n\ntours.md is there.", asked=[f"[pending] {GEAR}", "You marked"]),
        call("fs_write", path="gear.md", content="Boots\n", asked=GEAR),
        call("shell", command=CHECK),
        todo((TOURS, "done", "read it"), (GEAR, "done", "check.sh passed"), asked="both"),
        say("Yes, check.sh passed.\n\nBoth pages are there.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: met", asked="exit code: 0"),
    )
    window = await j.open_chat()
    end = await window.say("Write tours.md and gear.md for our hiking club.", approving=True)
    equal((end["outcome"], end["needs"]), ("checked", []), "how the turn ended")
    equal(j.read("gear.md"), "Boots\n", "the second page")
    shown = [(row["content"], row["status"]) for row in window.all("task_list")[-1]["items"]]
    equal(shown, [(TOURS, "done"), (GEAR, "done")], "the list the person sees")


@job(
    "What only the person can give is named at the end, and the next question gets its own answer."
)
async def what_the_person_must_give(j: Job) -> None:
    j.put("index.html", "<h1>Flowers</h1>\n<p>Phone:</p>\n")
    hours, phone = "Put in the opening hours", "Put in the new phone number"
    waits = "it comes on Monday"
    j.model.will(
        call("fs_read", path="index.html"),
        todo((hours, "in_progress"), (phone, "pending"), goal="The page is finished"),
        call("fs_edit", path="index.html", old_string="Phone:", new_string="9 to 18. Phone:"),
        call("shell", command="grep -c '9 to 18' index.html"),
        todo((hours, "done", "it is there"), (phone, "blocked", waits)),
        say(
            "Yes, grep passed.\n\nThe hours are in. The phone number is missing.",
            asked="You marked",
        ),
        call("shell", command="grep -c '9 to 18' index.html", asked="Review round 1"),
        say("Goal: needs the user, the new phone number", asked="exit code: 0"),
        say("A peony has fuller flowers.", asked="ranunculus"),
        # The engine asks about the step that is open since the first message; the person
        # did not ask for it now.
        say("Not asked for", asked="still has open work"),
    )
    window = await j.open_chat()
    text = "Finish index.html: open 9 to 18, and my new phone number. I get it on Monday."
    end = await window.say(text, approving=True)
    equal(end["outcome"], "needs_you", "how the turn ended")
    left = [{"kind": "blocked", "text": phone, "reason": waits}]
    equal(end["needs"], left, "what the person still has to give")
    holds(j.read("index.html"), "9 to 18", "the page")
    end = await window.say("What is the difference between a peony and a ranunculus?")
    equal((end["outcome"], end["needs"]), (None, []), "how the question ended")
    equal(window.answer(), "A peony has fuller flowers.", "the answer to the question")
