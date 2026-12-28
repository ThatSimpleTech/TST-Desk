"""What the model may not decide alone: questions to the person, and leave for a command."""

from wholejobs import WOKEN, Job, call, ending, equal, holds, job, say, todo

STEP = "Copy the plan"
CHECK = "diff plan.txt out/red.txt"
QUESTION = {"question": "Which name?", "options": [{"label": "red"}, {"label": "blue"}]}


@job("A question and a request for leave wait for the person and go on with what they said.")
async def question_and_approval(j: Job) -> None:
    j.put("plan.txt", "a plan\n")
    j.model.will(
        call("ask_user", questions=[QUESTION], asked="Copy the plan"),
        todo((STEP, "in_progress"), goal="A copy of the plan", asked="red"),
        call("shell", command="mkdir out && cp plan.txt out/red.txt"),
        call("shell", command=CHECK, asked="exit code: 0"),
        *ending(STEP, CHECK, "The copy is out/red.txt."),
    )
    window = await j.open_chat()
    await window.write("Copy the plan into a folder of its own.")
    card = await window.choose("red")
    equal(card["questions"][0]["question"], "Which name?", "the question on the card")
    # The command waits for its card: nothing is copied until it is answered.
    leave = await window.wait("approval_request")
    equal(sorted(j.files()), ["plan.txt"], "the files before the person said yes")
    await window.approve(leave)
    end = await window.end(approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    equal(j.read("out/red.txt"), "a plan\n", "the copy")
    holds(window.answer(), "The copy is out/red.txt.", "the answer")


@job(
    "What the person always allows is not asked again, in no later chat; anything else still is.",
    may_swap=WOKEN,
)
async def always_allow_is_kept(j: Job) -> None:
    for _ in range(3):
        j.model.will(call("shell", command="uname"), say("Linux.", asked="Linux"))
    # Allowed was this command, not each one that begins with it.
    j.model.will(call("shell", command="uname -n"), say("It is called desk.", asked="desk"))
    window = await j.open_chat()
    await window.write("Which system is this?")
    card = (await window.wait("approval_request"))["tool_call_id"]
    await window.send("always_allow", session_id=window.chat, tool_call_id=card)
    await window.end()

    async def again() -> None:
        await window.write("Is it still?")
        came = await window.wait("turn_complete", "approval_request")
        equal(came["type"], "turn_complete", "what comes of a command that is always allowed")
        equal(window.answer(), "Linux.", "the answer")

    await window.new_chat()
    await again()
    await j.engine.end()
    await j.start_again(window)
    await window.show(window.chat, window.last_seq() + 1)
    await again()
    await window.write("And what is it called?")
    asked = await window.wait("approval_request")
    equal(asked["arguments"], {"command": "uname -n"}, "the command on the next card")
    await window.approve(asked)
    await window.end()
    equal(window.answer(), "It is called desk.", "the last answer")
