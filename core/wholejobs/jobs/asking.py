"""What the model may not decide alone: questions to the person, and leave for a command."""

from wholejobs import Job, call, ending, equal, holds, job, todo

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
