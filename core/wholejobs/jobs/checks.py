"""What counts as checked: only what a check that passed said of the work as it is."""

from wholejobs import Answer, Job, Message, call, equal, job, lacks, say, todo, together

STEP = "Write a.txt"
ONE, TWO = "sh one.sh", "sh two.sh"


async def ends(j: Job, *answers: Answer) -> Message:
    """The end of a turn in which a.txt was written, and the model does this about it."""
    j.model.will(
        todo((STEP, "in_progress"), goal="a.txt is right"),
        call("fs_write", path="a.txt", content="a\n"),
        *answers,
    )
    window = await j.open_chat()
    end = await window.say("Write a.txt.", approving=True)
    equal(j.read("a.txt"), "a\n", "the file")
    return end


@job("A check that failed is named at the end, also when another one passed after it.")
async def another_check_hides_nothing(j: Job) -> None:
    j.put("one.sh", "test -s b.txt || { echo no b.txt; exit 1; }\n")
    j.put("two.sh", "test -s a.txt && echo two is right\n")
    end = await ends(
        j,
        call("shell", command=ONE),
        call("shell", command=TWO, asked="no b.txt"),
        todo((STEP, "done", "two.sh passed"), asked="two is right"),
        say("Yes, two.sh passed.\n\na.txt is there.", asked="You marked"),
        call("shell", command=TWO, asked="Review round 1"),
        say("Goal: met", asked="two is right"),
        say("Goal: met", asked=["These checks have not passed", f"`{ONE}`: exited with code 1"]),
    )
    failed = {"kind": "unsettled", "text": ONE, "reason": "exited with code 1"}
    equal((end["outcome"], end["needs"]), ("unchecked", [failed]), "how the turn ended")


@job("A command line that cannot be taken apart is no check that passed, whatever its exit code.")
async def unreadable_line_is_no_check(j: Job) -> None:
    j.put("one.sh", "echo a.txt is wrong; exit 1\n")
    # one.sh fails, and nobody can tell: the exit code is the last echo's, 0.
    line = f"{ONE} | tail -5; echo $(case x in x) echo that was it;; esac)"
    end = await ends(
        j,
        call("shell", command=line),
        todo((STEP, "done", "it is there"), asked=["exit code: 0", "a.txt is wrong"]),
        say("Yes, it is there.\n\na.txt is there.", asked="You marked"),
        call("shell", command=line, asked="Review round 1"),
        say("Goal: met", asked="that was it"),
        say("Goal: met", asked="does not say whether it passed"),
    )
    equal(end["outcome"], "unchecked", "how the turn ended")


@job("A check the model wrote with a slip in it counts no more once the mended one passes.")
async def mended_check_counts(j: Job) -> None:
    # It prints nothing: a traceback comes in one piece or in two, as the clock has it.
    script = "import sys; sys.exit(open('a.txt').read().strip() != '{}')"
    wrong, right = (f'python3 -c "{script.format(text)}"' for text in ("A", "a"))
    end = await ends(
        j,
        call("shell", command=wrong),
        call("shell", command=right, asked="exit code: 1"),
        todo((STEP, "done", "it says a"), asked="exit code: 0"),
        say("Yes, the script passed.\n\na.txt is there.", asked="You marked"),
        call("shell", command=right, asked="Review round 1"),
        say("Goal: met", asked="exit code: 0"),
    )
    equal((end["outcome"], end["needs"]), ("checked", []), "how the turn ended")


@job("When the model never says whether the goal is met, the end says so and not that it is done.")
async def unanswered_comparison_is_named(j: Job) -> None:
    check = "test -s a.txt"
    end = await ends(
        j,
        call("shell", command=check),
        todo((STEP, "done", "it is there"), asked="exit code: 0"),
        say("Yes, test passed.\n\na.txt is there.", asked="You marked"),
        call("shell", command=check, asked="Review round 1"),
        *(say("All is well.") for _ in range(3)),
    )
    unclear = {"kind": "unclear", "text": "The agent did not say whether the goal is met"}
    equal(end["outcome"], "unchecked", "how the turn ended")
    equal(end["needs"], [{**unclear, "reason": None}], "what the person is told")


#: What brings a job to its end once everything is written and `b.txt` can be looked for.
CHECK = "test -s a.txt && test -s b.txt"
TO_THE_END = (
    call("shell", command=CHECK),
    todo((STEP, "done", "both are there"), asked="exit code: 0"),
    say("Yes, test passed.\n\na.txt and b.txt are there.", asked="You marked"),
    call("shell", command=CHECK, asked="Review round 1"),
    say("Goal: met", asked="exit code: 0"),
)


@job("An edit that came in one reply with an unchecked yes is made, and not asked for again.")
async def edit_beside_the_answer(j: Job) -> None:
    end = await ends(
        j,
        todo((STEP, "done")),
        together(
            say("Yes, I wrote it.", asked="You marked"),
            call("fs_write", path="b.txt", content="b\n"),
        ),
        *TO_THE_END,
    )
    equal(j.read("b.txt"), "b\n", "the file of the edit that came with the answer")
    lacks("\n".join(r.text for r in j.model.calls), "Not run", "what the model was told")
    equal((end["outcome"], end["needs"]), ("checked", []), "how the turn ended")


@job("After an unchecked yes and its edit the next edit waits until a check has run.")
async def next_edit_waits_for_a_check(j: Job) -> None:
    end = await ends(
        j,
        todo((STEP, "done")),
        together(
            say("Yes, I wrote it.", asked="You marked"),
            call("fs_write", path="b.txt", content="b\n"),
        ),
        call("fs_write", path="b.txt", content="too early\n", asked="Reopened"),
        call("shell", command="grep -c b b.txt", asked="Not run: no check has run"),
        call("fs_write", path="b.txt", content="b again\n", asked="exit code: 0"),
        *TO_THE_END,
    )
    equal(j.read("b.txt"), "b again\n", "the file: the edit before the check was not made")
    equal((end["outcome"], end["needs"]), ("checked", []), "how the turn ended")
