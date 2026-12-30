"""A scheduled run that the engine's death cut goes on in the night, and has one receipt."""

import asyncio
import json

from wholejobs import (
    WOKEN,
    Job,
    Message,
    Window,
    call,
    equal,
    holds,
    job,
    say,
    todo,
    wait,
)
from wholejobs.jobs.asking_once import CHECK, HELD, LIST, MOVE, PHOTOS

HOUR = "2026-01-05T09:00:00+00:00"
#: Each run of it leaves a line, so that a second one would be seen.
REPORT, WRITTEN = "Write the report", "test -s report.txt"
LETTER, SENT = "Send the letter", "test -s letters.txt"
SEND = "echo sent >> letters.txt; echo half > half.txt; sleep 60; echo sent > done.txt"


async def _due(j: Job, window: Window, instruction: str, permissions: str) -> str:
    """Save a job whose hour has passed, and close the window: it runs with nobody there."""
    saved = await window.ask(
        "save_job",
        "job_list",
        instruction=instruction,
        workspace=str(j.work),
        next_run=HOUR,
        deliver_to="window",
        permissions=permissions,
    )
    await window.leave()
    return str(saved["saved"])


def _row(j: Job) -> Message:
    """The job as the engine's own file has it."""
    (row,) = json.loads((j.data / "scheduler/jobs.json").read_text("utf-8"))["jobs"]
    return Message(row)


async def _receipt(j: Job, status: str) -> None:
    """Until the schedule has it; the job's own time ends a wait for nothing."""
    while _row(j)["last_status"] != status:  # noqa: ASYNC110 - files tell nobody
        await asyncio.sleep(0.05)
    await j.saved()


async def _cut(j: Job, text: str = "") -> None:
    """The engine dies once all is on disk. Nobody opens a window after its next start."""
    await j.saved(text)
    await j.engine.kill()
    await j.engine.start()


async def _entry(window: Window, job_id: str, *run: object) -> Message:
    """The job's card in the morning. *run*: how the one line of its runs ends."""
    await window.come_back()
    (entry,) = (await window.ask("list_jobs", "job_list"))["jobs"]
    runs = (await window.ask("list_job_runs", "job_runs", job_id=job_id))["runs"]
    told = [(r["trigger"], r["scheduled_for"], r["status"], r["outcome"]) for r in runs]
    equal(told, [("schedule", HOUR, *run)], "the runs of the job")
    rows = (await window.ask("list_sessions", "session_list"))["sessions"]
    equal(len(rows), 2, "the chats: the person's, and that of the one run")
    await window.show(entry["last_session_id"])
    return Message(entry)


@job(
    "A scheduled job that asks at the end and is killed in the middle goes on by itself, asks "
    "nobody in the night, and does the rest after one answer in the morning.",
    long=True,
    may_swap=WOKEN,
)
async def cut_night_job_asks_once(j: Job) -> None:
    j.put("old.txt", "old\n")
    j.model.will(
        todo((LIST, "in_progress"), (PHOTOS, "pending"), goal="A list and a tidy folder"),
        call("shell", command=MOVE),
        say("Now the ", wait("never"), "list.", asked=HELD),
        call("fs_write", path="list.txt", content="old\n", asked=HELD),
        call("shell", command=CHECK, asked="list.txt"),
        todo((LIST, "done", "it is there"), (PHOTOS, "blocked", "your yes"), asked="old"),
        say(f"Yes, {CHECK} passed.\n\nThe list is there.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: needs the user, a yes to moving the photo", asked="exit code: 0"),
    )
    window = await j.open_chat()
    job_id = await _due(j, window, "Tidy up and write a list.", "at_end")
    await j.model.waits("never")
    await _cut(j, "Now the ")
    await _receipt(j, "ok")
    entry = await _entry(window, job_id, "ok", "needs_you")
    equal((entry["paused"], entry["next_run"]), (True, None), "when a job for one hour runs again")
    equal(window.all("approval_request"), [], "what stopped the work")
    equal(sorted(j.files()), ["list.txt", "old.txt"], "the files before the answer")
    equal(len({m["seq"] for m in window.all("turn_resumed")}), 1, "the lines that it goes on")
    (waits,) = window.all("asks_waiting")[-1]["asks"]
    equal(waits["arguments"]["command"], MOVE, "what the list asks for")
    j.model.will(
        call("shell", command=MOVE, asked=f"Allowed: Run `{MOVE}`"),
        call("shell", command="ls archive", asked="exit code: 0"),
        todo((LIST, "done", "it is there"), (PHOTOS, "done", "it is there"), asked="old.txt"),
        say("Yes, ls archive passed.\n\nThe old photo is in archive.", asked="You marked"),
        call("shell", command="ls archive", asked="Review round 1"),
        say("Goal: met", asked="old.txt"),
        say("Goal: met", asked="Reading files is not a check"),
    )
    night = window.last_seq()
    await window.send("answer_held_asks", session_id=window.chat, allow=[waits["id"]], deny=[])
    await window.wait("turn_complete", fits=lambda m: m["seq"] > night)
    equal(sorted(j.files()), ["archive/old.txt", "list.txt"], "what the morning did")


@job(
    "A scheduled job that is killed while a command of it does something does not run the command "
    "again, and the engine starts no second run.",
    long=True,
    may_swap=WOKEN,
)
async def cut_night_job_in_an_action(j: Job) -> None:
    j.model.will(
        todo((LETTER, "in_progress"), goal="A sent letter"),
        call("shell", command=SEND),
        call("shell", command="cat letters.txt", asked="Not finished: TST Desk restarted"),
        call("shell", command=SENT, asked="sent"),
        todo((LETTER, "done", f"{SENT} passed"), asked="exit code: 0"),
        say("The letter is sent.\n\nGoal: met", asked="No item is left to work"),
    )
    window = await j.open_chat()
    job_id = await _due(j, window, LETTER, "free")
    while "half.txt" not in j.files():  # noqa: ASYNC110 - files tell nobody
        await asyncio.sleep(0.05)
    await _cut(j)
    await _receipt(j, "ok")
    entry = await _entry(window, job_id, "ok", "checked")
    holds(entry["last_summary"], "The letter is sent.", "the receipt")
    equal(j.read("letters.txt"), "sent\n", "how often the letter was sent")


@job(
    "A scheduled job that was at work when TST Desk was closed goes on at the next start, as the "
    "same run.",
    long=True,
    may_swap=WOKEN,
)
async def quit_during_a_night_job(j: Job) -> None:
    j.model.will(
        say("One. ", wait("never"), "Two."),
        say("One, two.", asked="Count to two"),
    )
    window = await j.open_chat()
    job_id = await _due(j, window, "Count to two", "ask")
    await j.model.waits("never")
    await j.saved("One. ")
    await j.engine.end()
    await j.start()
    await _receipt(j, "ok")
    equal((await _entry(window, job_id, "ok", None))["last_summary"], "One, two.", "the receipt")


@job(
    "A scheduled job that waited for a yes when the engine died waits on with its card, and goes "
    "on once the yes is there.",
    long=True,
    may_swap=WOKEN,
)
async def cut_night_job_waits_for_a_yes(j: Job) -> None:
    j.model.will(
        todo((REPORT, "in_progress"), goal="A report"),
        call("shell", command="echo well > report.txt"),
        call("shell", command=WRITTEN, asked="exit code: 0"),
        todo((REPORT, "done", f"{WRITTEN} passed"), asked="exit code: 0"),
        say("The report is there.\n\nGoal: met", asked="No item is left to work"),
    )
    window = await j.open_chat()
    job_id = await _due(j, window, REPORT, "ask")
    await _receipt(j, "waiting")
    await _cut(j, '"approval_request"')
    entry = await _entry(window, job_id, "waiting", None)
    equal(entry["last_status"], "waiting", "the receipt after the hard stop")
    equal(j.files(), {}, "the files before the yes")
    await window.wait("approval_request")  # the card from before, with the chat's story
    await window.end(approving=True)
    listed = await window.wait("job_list", fits=lambda m: m["jobs"][0]["last_status"] != "waiting")
    (entry,) = listed["jobs"]
    equal((entry["last_status"], entry["last_outcome"]), ("ok", "checked"), "the receipt")
    equal(j.read("report.txt"), "well\n", "the report")


@job(
    "After a second hard stop at the same step a scheduled job waits for its person, says so, and "
    "goes on once they let it.",
    long=True,
    may_swap=WOKEN,
)
async def night_job_after_two_crashes(j: Job) -> None:
    j.model.will(
        say("One. ", wait("the first")),
        say("One and ", wait("the second")),
        say("One, two.", asked="Count to two"),
    )
    window = await j.open_chat()
    job_id = await _due(j, window, "Count to two", "ask")
    for gate, told in (("the first", "One. "), ("the second", "One and ")):
        await j.model.waits(gate)
        await _cut(j, told)
    await _receipt(j, "waiting")
    entry = await _entry(window, job_id, "waiting", None)
    holds(entry["last_summary"], "TST Desk crashed twice at the same step", "why it waits")
    equal(len(j.model.calls), 2, "the model calls while it waits")
    await window.send("resume", session_id=window.chat)
    listed = await window.wait("job_list", fits=lambda m: m["jobs"][0]["last_status"] == "ok")
    equal(listed["jobs"][0]["last_summary"], "One, two.", "the receipt")
