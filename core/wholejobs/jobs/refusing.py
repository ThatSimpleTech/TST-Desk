"""The person says no: it is not done, the model hears why, and what is left is named."""

from wholejobs import Job, call, equal, holds, job, say, todo

MOVE, DOUBLES = "Put the old photo away", "Delete the doubles"
CHECK = "test -e archive/old.txt"
KEEP = "Keep the old ones, only move them."


@job("What the person refuses is not done; the model hears why, and what stays undone is named.")
async def refused_commands(j: Job) -> None:
    for name in ("old", "twice"):
        j.put(f"photos/{name}.txt", f"{name}\n")
    no = "you said no to deleting them"
    j.model.will(
        todo((MOVE, "in_progress"), (DOUBLES, "pending"), goal="A tidy folder"),
        call("shell", command="rm photos/old.txt"),
        call("shell", command="mkdir archive && mv photos/old.txt archive/", asked=KEEP),
        call("shell", command=CHECK, asked="exit code: 0"),
        call("shell", command="rm photos/twice.txt", asked="exit code: 0"),
        todo((MOVE, "done", "it is there"), (DOUBLES, "blocked", no), asked="Denied by user"),
        say("Yes, test passed.\n\nThe old photo is in archive.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: needs the user, a yes to deleting the doubles", asked="exit code: 0"),
    )
    window = await j.open_chat()
    await window.write("Tidy up the photos folder.")
    await window.deny(reason=KEEP)
    said_no = await window.wait("tool_result", tool_call_id="call_2_0")
    equal(said_no["error_code"], "approval_denied", "what the refused command came to")
    equal(sorted(j.files()), ["photos/old.txt", "photos/twice.txt"], "the files after the no")
    for _ in range(2):
        await window.approve()
    await window.deny()
    end = await window.end(approving=True)
    equal(end["outcome"], "needs_you", "how the turn ended")
    left = [{"kind": "blocked", "text": DOUBLES, "reason": no}]
    equal(end["needs"], left, "what the person is told is left")
    equal(sorted(j.files()), ["archive/old.txt", "photos/twice.txt"], "the files at the end")
    holds(window.answer(), "The old photo is in archive.", "the answer")
