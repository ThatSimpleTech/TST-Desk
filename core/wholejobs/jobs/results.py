"""What a job leaves: the file to look at, which files changed, and a first version early."""

import base64
import hashlib

from wholejobs import WOKEN, Answer, Job, Message, Window, call, equal, holds, job, lacks, say, todo
from wholejobs import wait as until
from wholejobs.jobs.alerts import _hello, _pocket, _rang

WRITE, STYLE = "Write cards.html", "Give the cards colours"
PAGE = "<h1>Pancakes</h1>\n"
#: Two files that only a command touches.
COMMAND = "echo 'h1 {}' > style.css && rm old.txt"
CHECK = "sh look.sh"
LOOK = "grep -c Pancakes cards.html\n"
ASKED = "Make cards.html of my recipes."


def _begin(j: Job) -> None:
    j.put("old.txt", "old\n")
    j.put("look.sh", LOOK)


def _cards(report: str) -> tuple[Answer, ...]:
    """The model makes the cards and says so: a first version is there."""
    return (
        todo((WRITE, "in_progress"), (STYLE, "pending"), goal="Recipe cards to print"),
        call("fs_write", path="cards.html", content=PAGE),
        call("fs_write", path="notes.md", content="Pancakes\n"),
        call("shell", command=COMMAND),
        call("shell", command=CHECK),
        todo((WRITE, "done", "read it"), (STYLE, "done", "looked at it")),
        say(f"Yes, both are done.\n\n{report}", asked="You marked"),
    )


def _checked() -> tuple[Answer, ...]:
    return (
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: met", asked="exit code: 0"),
    )


async def _copy(window: Window, chat: str, file: Message) -> bytes:
    """The bytes of a copy that Open on another device got."""
    here = {"session_id": chat, "artifact_id": file["artifact_id"], "offset": 0}
    piece = await window.ask("read_artifact_chunk", "artifact_chunk", **here)
    data = base64.b64decode(piece["data_b64"], validate=True)
    equal(hashlib.sha256(data).hexdigest(), file["sha256"], "the copy's hash")
    return data


async def _first_version(window: Window) -> Message:
    """The person says yes to each call until the app begins to check the finished work."""
    while True:
        told = await window.wait("approval_request", "todo_loop", session_id=window.chat)
        if told["type"] == "approval_request":
            await window.approve(told)
        elif told["kind"] == "review_started":
            return told


async def _refused(window: Window, chat: str, path: str, *, send: bool) -> str:
    await window.send("open_result", session_id=chat, path=path, send=send)
    error = await window.wait("error", in_reply_to="open_result", files=[path])
    return str(error["code"])


@job(
    "The end of a job names its result and counts what changed, commands included; the result "
    "opens here and on the phone, and nothing else does.",
    may_swap=WOKEN,
)
async def result_is_shown(j: Job) -> None:
    _begin(j)
    j.put("mine.txt", "mine\n")
    j.model.will(*_cards("The cards are in cards.html."), *_checked())
    window = await j.open_chat()
    phone = await j.phone(window)
    chat = window.chat
    end = await window.say(ASKED, approving=True)
    equal((end["card"]["state"], end["result"]), ("done", ["cards.html"]), "the end of the job")
    changed = {file["path"]: file["change"] for file in end["changed"]}
    four = {"cards.html": "added", "notes.md": "added", "old.txt": "removed", "style.css": "added"}
    equal((end["changed_count"], changed), (4, four), "what changed")

    # Behind the number: each file, before and now, also after a restart.
    turn = {"session_id": chat, "turn_id": end["turn_id"]}
    shown = await window.ask("show_turn_changes", "turn_changes", **turn)
    equal({file["path"]: file["change"] for file in shown["files"]}, four, "the list")
    for line in ("+<h1>Pancakes</h1>", "-old", "+h1 {}"):
        holds(shown["diff"], line, "the files before and now")

    # Here it opens where it lies; the phone gets a copy, the same one when it asks again.
    here = {"session_id": chat, "path": "cards.html"}
    opened = await window.ask("open_result", "result_file", **here)
    equal((opened["full_path"], opened["file"]), (str(j.work / "cards.html"), None), "Open here")
    sent = await phone.ask("open_result", "result_file", send=True, **here)
    equal((sent["full_path"], sent["whole"]), (None, True), "Open on the phone")
    equal(await _copy(phone, chat, sent["file"]), PAGE.encode(), "the page on the phone")
    again = await phone.ask("open_result", "result_file", send=True, **here)
    equal(again["file"], sent["file"], "Open once more")
    for path in ("notes.md", "mine.txt", "../work/cards.html", str(j.work / "cards.html")):
        for send in (False, True):
            equal(await _refused(phone, chat, path, send=send), "not_a_result", f"opening {path}")

    await j.engine.end()
    await window.closed()
    await j.start()
    late = await j.window()
    await late.show(chat)
    replayed = late.all("turn_complete")[-1]
    equal((replayed["result"], replayed["changed_count"]), (["cards.html"], 4), "the end later")
    later = await late.ask("show_turn_changes", "turn_changes", **turn)
    equal((later["files"], later["diff"]), (shown["files"], shown["diff"]), "the list later")
    (j.work / "cards.html").unlink()
    equal(await _refused(late, chat, "cards.html", send=False), "file_missing", "a file that went")


@job(
    "A first version is told once, in the chat and to the phone, also when the engine starts "
    "again while it is being checked."
)
async def first_version_is_told_once(j: Job) -> None:
    _begin(j)
    j.model.will(
        *_cards("The cards are in cards.html."),
        say(until("it is being checked"), "Goal: met", asked="Review round 1"),
        *_checked(),
    )
    window = await j.open_chat()
    line = await _pocket(j, window)
    await window.write(ASKED)
    first = await _first_version(window)
    equal((first["round"], first["result"]), (1, ["cards.html"]), "the first version")
    ready = ("first_version", "A first version is ready")
    alert = await line.wait("alert", kind=ready[0])
    told = (alert["title"], alert["text"])
    equal(told, (ready[1], "cards.html. It is still being checked."), "the alert on the phone")

    await j.saved("")
    await j.engine.kill()
    await j.start()
    await window.come_back()
    await line.connect()
    await _hello(line)
    end = await window.end(approving=True)
    equal((end["card"]["state"], end["result"]), ("done", ["cards.html"]), "the end of the job")
    await line.wait("alert", kind="ended")
    equal(_rang(line).count(ready), 1, "how often the phone rang for it")
    fresh = await j.window()
    await fresh.show(window.chat)
    named = [event["result"] for event in fresh.all("todo_loop") if event["result"]]
    equal(named, [["cards.html"]], "how often the chat says so")


@job(
    "'Good enough' ends the check. The end shows the first version as the result, and says that "
    "the check had changed it."
)
async def good_enough_ends_it(j: Job) -> None:
    _begin(j)
    j.model.will(
        *_cards("The cards are in cards.html."),
        call(
            "fs_write", path="cards.html", content=f"{PAGE}<p>3 eggs</p>\n", asked="Review round 1"
        ),
        say(until("never"), "Goal: met"),
        say("Twelve cards.", asked="How many"),
    )
    window = await j.open_chat()
    await window.write(ASKED)
    first = await _first_version(window)
    equal(first["result"], ["cards.html"], "the first version")
    asked = len(_cards("")) + 2
    await window.until(lambda: len(j.model.calls) == asked or None, "the model asked to check")
    await window.send("stop_turn", session_id=window.chat, good_enough=True)
    end = await window.end()
    equal(end["error_code"], "stopped", "how the turn ended")
    line = "cards.html was changed after the first version."
    card = {"state": "unchecked", "line": line, "more": 0, "wakes": False}
    equal(end["card"], card, "its card")
    equal((end["result"], end["changed_count"]), (["cards.html"], 4), "what it shows")
    await window.say("How many are there?")
    equal(window.answer(), "Twelve cards.", "the next answer")
    lacks(str(window.all("turn_complete")[-1]["result"]), "cards.html", "the end of a question")
