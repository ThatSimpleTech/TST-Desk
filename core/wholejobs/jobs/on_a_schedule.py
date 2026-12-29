"""Work that runs at its hour, with nobody there."""

import asyncio

from wholejobs import Job, Message, call, equal, holds, job, say, todo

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


@job(
    "Asked for another hour and then for a pause, the agent proposes each, and the job changes "
    "only on the person's yes."
)
async def agent_changes_a_job(j: Job) -> None:
    window = await j.open_chat()
    text = "Read the mail and write mail.txt."
    saved = await window.ask(
        "save_job",
        "job_list",
        instruction=text,
        workspace=str(j.work),
        cadence="0 7 * * *",
        timezone="UTC",
        deliver_to="window",
    )
    job_id = str(saved["saved"])

    async def entry() -> tuple[object, ...]:
        (row,) = (await window.ask("list_jobs", "job_list"))["jobs"]
        return row["id"], row["instruction"], row["cadence"], row["paused"]

    async def answer(card: Message, kind: str, **more: object) -> None:
        fields = {"proposal_id": card["proposal_id"], **more}
        await window.send(kind, **fields)
        await window.wait("schedule_proposal_decision")

    async def yes(card: Message) -> None:
        # What the window sends: the card as it shows it, and never the job's id.
        await answer(
            card,
            "save_job",
            proposal_session_id=window.chat,
            workspace=card["workspace"],
            instruction=card["instruction"],
            cadence=card["cadence"],
            next_run=card["next_run"],
            timezone=card["timezone"],
        )

    before = (job_id, text, "0 7 * * *", False)
    j.model.will(
        call("schedule_list", asked="an hour later"),
        call("schedule_propose", job_id=job_id, cadence="0 8 * * *", asked=job_id),
        say("It is proposed.", asked=f"Job {job_id} is as it was"),
    )
    await window.say("Make the mail job an hour later.")
    card = window.all("schedule_proposal")[-1]
    equal((card["job_id"], card["stop"]), (job_id, False), "which job the card names")
    equal((card["was"]["cadence"], card["cadence"]), ("0 7 * * *", "0 8 * * *"), "its hours")
    equal(await entry(), before, "the job before the person's yes")
    await yes(card)
    after = (job_id, text, "0 8 * * *", False)
    equal(await entry(), after, "the job after it")

    j.model.will(
        call("schedule_propose", job_id=job_id, stop=True, asked="while I am away"),
        say("The pause is proposed.", asked=f"Job {job_id} is as it was"),
    )
    await window.say("No mail job while I am away, please.")
    card = window.all("schedule_proposal")[-1]
    equal((card["stop"], card["was"]["instruction"]), (True, text), "the card for the pause")
    await answer(card, "dismiss_schedule_proposal", session_id=window.chat)
    equal(await entry(), after, "the job after a no")

    j.model.will(
        call("schedule_propose", job_id=job_id, stop=True, asked="do pause it"),
        say("Proposed once more.", asked=f"Job {job_id} is as it was"),
    )
    await window.say("I was wrong, do pause it.")
    await yes(window.all("schedule_proposal")[-1])
    equal(await entry(), (*after[:3], True), "the job after the yes to the pause")
    equal(j.files(), {}, "what ran meanwhile")
