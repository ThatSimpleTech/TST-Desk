"""Work that runs at its hour, with nobody there."""

import asyncio

from wholejobs import Job, call, equal, holds, job, say, todo

REPORT, SEND = "Write report.txt", "Send it"
CHECK = "test -s report.txt"


async def _receipt(j: Job, text: str) -> None:
    """Until it stands in the schedule; the job's own time ends a wait for nothing."""
    while True:
        if text in (j.data / "scheduler/jobs.json").read_text("utf-8"):
            return
        await asyncio.sleep(0.05)


@job(
    "A job runs at its hour with no window open, waits where it needs a yes, and its receipt "
    "says how it really ended.",
    long=True,
)
async def scheduled_job_runs(j: Job) -> None:
    why = "no address to send it to"
    j.model.will(
        todo((REPORT, "in_progress"), (SEND, "pending"), goal="The report", asked="weekly report"),
        call("shell", command="echo well > report.txt"),
        call("shell", command=CHECK, asked="exit code: 0"),
        todo((REPORT, "done", "it is there"), (SEND, "blocked", why)),
        say("Yes, test passed.\n\nThe report is written, not sent.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: needs the user, an address", asked="exit code: 0"),
    )
    window = await j.open_chat()
    # As the Schedule page saves it. An hour that has passed is due at the engine's next look.
    saved = await window.ask(
        "save_job",
        "job_list",
        instruction="Write and send the weekly report.",
        workspace=str(j.work),
        next_run="2026-01-05T09:00:00+00:00",
        deliver_to="window",
    )
    await window.leave()
    await j.saved('"approval_request"')
    # The request stands in the chat before the schedule has the receipt, and the run is over a
    # moment after that. A window that comes back in between is told of a run that still goes on.
    await _receipt(j, '"waiting"')
    await j.saved()
    await window.come_back()
    listed = await window.ask("list_jobs", "job_list")
    (entry,) = listed["jobs"]
    equal(entry["last_status"], "waiting", "the receipt while a yes is missing")
    equal(j.files(), {}, "the files before the yes")
    await window.show(entry["last_session_id"])
    end = await window.end(approving=True)
    equal(end["outcome"], "needs_you", "how the turn ended")
    holds(window.answer(), "The report is written, not sent.", "the answer in its chat")
    listed = await window.wait("job_list", fits=lambda m: m["jobs"][0]["last_status"] == "ok")
    (entry,) = listed["jobs"]
    equal(entry["last_outcome"], "needs_you", "the receipt")
    equal((entry["paused"], entry["next_run"]), (True, None), "when a job for one hour runs again")
    equal(entry["last_card"], "needs_you", "the title beside the receipt")
    receipt = "An address.\nThe report is written, not sent."
    equal(entry["last_summary"], receipt, "what the receipt says")
    listed = await window.ask("list_job_runs", "job_runs", job_id=saved["saved"])
    told = [(run["trigger"], run["outcome"], run["card"]) for run in listed["runs"]]
    equal(told, [("schedule", "needs_you", "needs_you")], "the runs of the job")
    equal(j.read("report.txt"), "well\n", "the report")
