"""How each check ended, also one that a command line hides, and what a goal in words asks for."""

from collections.abc import Callable

from wholejobs import Answer, Job, Message, Request, call, equal, job, say, todo

STEP = "Write a.txt"
TEST, LINT = "sh test.sh", "sh lint.sh"
PIPED = f"{TEST} 2>&1 | tail -5"


async def ends(j: Job, *answers: Answer) -> Message:
    """The end of a turn in which a.txt was written, and the model does this about it."""
    j.put("test.sh", "echo 12 tests; test -s b.txt || { echo no b.txt; exit 1; }\n")
    j.put("lint.sh", "test -s a.txt && echo tidy\n")
    j.model.will(
        todo((STEP, "in_progress"), goal="a.txt is right"),
        call("fs_write", path="a.txt", content="a\n"),
        *answers,
    )
    window = await j.open_chat()
    return await window.say("Write a.txt.", approving=True)


@job("Of two checks in one line the one that failed is known, although the line ended with 0.")
async def two_checks_in_one_line(j: Job) -> None:
    line = f"{TEST}; {LINT}"
    said = ["exit code: 0", f"exit code 1 from: {TEST}"]
    end = await ends(
        j,
        call("shell", command=line),
        todo((STEP, "done", "lint.sh passed"), asked=said),
        say("Yes, lint.sh passed.\n\na.txt is there.", asked="You marked"),
        # A yes that the shell knows better of opens the step again.
        todo((STEP, "blocked", "no b.txt"), asked="the last one exited with code 1"),
        say("a.txt is there, and test.sh wants a b.txt."),
        call("shell", command=line, asked="Review round 1"),
        say("Goal: met", asked=said),
        say("Goal: met", asked=f"`{line}`: exited with code 1: {TEST}"),
    )
    left = {"kind": "check", "text": line, "reason": f"exited with code 1: {TEST}"}
    equal(end["outcome"], "needs_you", "how the turn ended")
    equal([need for need in end["needs"] if need["kind"] != "blocked"], [left], "what is named")


@job("Tests that failed in front of a pipe need the person, whatever the model says of them.")
async def failure_in_front_of_a_pipe(j: Job) -> None:
    end = await ends(
        j,
        call("shell", command=PIPED),
        todo((STEP, "done", "the tests ran"), asked=["exit code: 0", f"exit code 1 from: {TEST}"]),
        say("Yes, the tests ran.\n\na.txt is there.", asked="You marked"),
        todo((STEP, "blocked", "no b.txt"), asked="the last one exited with code 1"),
        say("a.txt is there."),
        call("shell", command=PIPED, asked="Review round 1"),
        say("Goal: met", asked="12 tests"),
        say("Goal: met", asked=f"`{PIPED}`: exited with code 1"),
    )
    left = {"kind": "check", "text": PIPED, "reason": "exited with code 1"}
    equal(end["outcome"], "needs_you", "how the turn ended")
    equal([need for need in end["needs"] if need["kind"] != "blocked"], [left], "what is named")


@job("Tests that passed in front of a pipe are a check that passed, and nothing is asked of them.")
async def pass_in_front_of_a_pipe(j: Job) -> None:
    end = await ends(
        j,
        call("fs_write", path="b.txt", content="b\n"),
        call("shell", command=PIPED),
        todo((STEP, "done", "the tests pass"), asked=f"exit code 0 from: {TEST}"),
        say("Yes, the tests pass.\n\na.txt is there.", asked="You marked"),
        call("shell", command=PIPED, asked="Review round 1"),
        say("Goal: met", asked=f"exit code 0 from: {TEST}"),
    )
    equal((end["outcome"], end["needs"]), ("checked", []), "how the turn ended")


def judged(says: str) -> Callable[[Request], bool]:
    """Requests that ask whether the goal is met, and in which this stands."""

    def asks(request: Request) -> bool:
        return "definition-of-done item" in request.text and says in request.text

    return asks


@job("A goal that every test passes is not met because the model says so: a test has to run.")
async def goal_needs_a_run(j: Job) -> None:
    j.put("test.sh", "test -s a.txt && echo 12 tests passed\n")
    # What stands in for the judge goes by what the app says that it saw.
    j.model.when(judged("No test, build, lint or type check has run."), say("RED"))
    j.model.when(judged(f"- `{TEST}`: passed\n"), say("GREEN", asked="12 tests passed"))
    j.model.will(
        say("Every test passes."),
        todo((STEP, "in_progress"), goal="every test passes", asked="every test passes"),
        call("shell", command=TEST),
        todo((STEP, "done", "the tests pass"), asked="exit code: 0"),
        say("Yes, the tests pass: 12 of them.\n\nEvery test passes.", asked="You marked"),
        call("shell", command=TEST, asked="Review round 1"),
        say("Goal: met", asked="exit code: 0"),
    )
    j.put("a.txt", "a\n")
    window = await j.open_chat()
    await window.say("/goal every test passes", approving=True)
    checks = [(row["outcome"], row["items"][0]["passed"]) for row in window.all("stop_check")]
    equal(checks, [("retry", False), ("passed", True)], "what the app found of the goal")
