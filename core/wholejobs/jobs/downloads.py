"""Files the model gives the person: how a window and a phone get them."""

import base64
import hashlib

from wholejobs import WOKEN, Job, Message, Window, call, equal, job, lacks, say, together

#: Shaped like a key, and none; in two parts, so that nobody's search for lost keys finds it.
KEY = "sk-or-" + "v1-" + "77aa66bb55cc44dd" * 4
#: Longer than one piece of a download, and with every byte there is.
REPORT = KEY.encode() + bytes(range(256)) * 2400


async def _piece(window: Window, chat: str, file: str, offset: int, **more: int) -> Message:
    fields = {"session_id": chat, "artifact_id": file, "offset": offset, **more}
    return await window.ask("read_artifact_chunk", "artifact_chunk", **fields)


async def _download(window: Window, chat: str, file: str) -> bytes:
    """The whole file, piece by piece, as a window fetches it; checked by its hash."""
    data = b""
    while True:
        piece = await _piece(window, chat, file, len(data))
        equal(piece["error_code"], None, "a piece of the download")
        data += base64.b64decode(piece["data_b64"], validate=True)
        if piece["eof"]:
            break
    equal((len(data), hashlib.sha256(data).hexdigest()), (piece["size"], piece["sha256"]), "it")
    return data


@job(
    "A file the model sends can be fetched whole, by a phone and after a restart, and none else.",
    may_swap=WOKEN,
)
async def files_can_be_fetched(j: Job) -> None:
    j.put("report.bin", REPORT)
    j.put("plan.txt", "a plan\n")
    j.model.will(
        together(
            call("send_file", files=["report.bin", "plan.txt"], caption="Both of them"),
            call("show_artifact", title=f"Notes {KEY}", content="# Notes\n", name="notes.md"),
        ),
        say("Here they are."),
    )
    window = await j.open_chat()
    phone = await j.phone(window)
    chat = window.chat
    await window.say("Send me the report and the plan.")
    listed = await window.ask("list_artifacts", "artifact_list", session_id=chat)
    files = {file["name"] or file["title"]: file for file in listed["artifacts"]}
    report = files["report.bin"]["artifact_id"]
    equal(files["report.bin"]["size"], len(REPORT), "the size in the list")
    lacks(str(listed), KEY, "the list")
    # What was sent is a copy: the file may change or go.
    (j.work / "report.bin").unlink()
    here = {"session_id": chat}
    opened = await window.ask("open_artifact", "artifact", artifact_id=report, **here)
    equal(opened["sha256"], hashlib.sha256(REPORT).hexdigest(), "the hash of the opened file")
    # A download is the file itself, so what looks like a key stays in it.
    equal(await _download(phone, chat, report), REPORT, "the report on the phone")

    # The wrong ways: behind its end, another file, another chat, a path.
    end = await _piece(window, chat, report, len(REPORT))
    equal((end["data_b64"], end["eof"]), ("", True), "a piece at the end")
    behind = await _piece(window, chat, report, len(REPORT) + 1)
    equal((behind["error_code"], behind["data_b64"]), ("bad_range", ""), "a piece behind it")
    shown = files["notes.md"]["artifact_id"]
    for place, file, code in (
        (chat, "0" * 32, "artifact_not_found"),
        ("nobody", report, "artifact_not_found"),
        ("../" + chat, report, "artifact_not_found"),
        (chat, shown, "not_a_sent_file"),
    ):
        none = await _piece(window, place, file, 0)
        equal(none["error_code"], code, f"what is no file that was sent, in {place[:6]}")
    await window.send("open_artifact", artifact_id="0" * 32, **here)
    equal((await window.wait("error"))["code"], "artifact_not_found", "opening no file")
    await window.send("read_artifact_chunk", artifact_id="../../config.yaml", offset=0, **here)
    equal((await window.wait("error"))["code"], "bad_request", "a path instead of an id")

    # After a restart, too; but not when the copy is another one by now, or none.
    await j.engine.end()
    await window.closed()
    await j.start()
    late = await j.window()
    equal(await _download(late, chat, report), REPORT, "the report after a restart")
    # The question for the file woke the chat; what it writes in it then comes before the end.
    await j.saved("")
    (copy,) = [p for p in (j.data / "sessions" / chat).rglob("report.bin") if p.is_file()]
    # Of another length: that is all the engine looks at. The window adds up the hash.
    copy.write_bytes(REPORT + b"?")
    equal((await _piece(late, chat, report, 0))["error_code"], "changed", "a copy that differs")
    copy.unlink()
    gone = await _piece(late, chat, report, 0)
    equal(gone["error_code"], "artifact_not_found", "a copy that is gone")


@job("A file is offered under a name that says what it is and that every computer can take.")
async def names_of_sent_files(j: Job) -> None:
    # Turned round in the middle, the first looks like a text and is a program.
    names = {
        "plan\u202etxt.exe": "plantxt.exe",
        "a\u2066b\u2069\u200f.txt": "ab.txt",
        "two\nlines\x07.txt": "twolines.txt",
        "what?<is>|this*.txt": "what__is__this_.txt",
        "con.txt": "_con.txt",
        "é" * 100 + ".txt": "é" * 58 + ".txt",
    }
    for number, name in enumerate(names):
        j.put(name, f"{number}\n")
    j.model.will(call("send_file", files=list(names)), say("Here they are."))
    window = await j.open_chat()
    await window.say("Send me all of them.", approving=True)
    listed = await window.ask("list_artifacts", "artifact_list", session_id=window.chat)
    given = [file["name"] for file in listed["artifacts"]]
    equal(sorted(given), sorted(names.values()), "the names of the files")


@job("Handing over a file leaves the start of the request as it was, so nothing is read again.")
async def sending_changes_no_tools(j: Job) -> None:
    j.put("report.txt", "50 on Monday\n")
    j.model.will(
        call("fs_read", path="report.txt"),
        call("send_file", files=["report.txt"], asked="50 on Monday"),
        say("Here it is."),
        say("On Monday there were 50."),
    )
    window = await j.open_chat()
    await window.say("Read the report and send it to me.")
    await window.say("What does it say?")
    first, *others = [request.body["tools"] for request in j.model.calls]
    equal([tools == first for tools in others], [True] * 3, "whether the tools are the same")
    listed = await window.ask("list_artifacts", "artifact_list", session_id=window.chat)
    equal([file["name"] for file in listed["artifacts"]], ["report.txt"], "the files sent")
