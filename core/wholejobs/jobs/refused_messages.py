"""Messages the engine does not take: the person hears why, and nothing has begun."""

from collections.abc import Mapping
from typing import Any

from wholejobs import Job, equal, holds, job, say, wait

#: The project's limits as shipped: 4 MB for a file, 8 MB and 10 files for a message.
MB = 1_000_000
#: A text that is one letter many times over as it is sent, too, which `compare` reads quickly.
U = b"U"


@job("A message that cannot be taken is refused with its reason, and the next one goes through.")
async def refused_messages(j: Job) -> None:
    j.model.will(
        say("One. ", wait("asked"), "Two.", asked="Count to two."),
        say("Three. ", wait("quit soon"), "Four.", asked="Go on."),
        say("It says hello.", asked="What does it say?"),
    )
    window = await j.open_chat()
    chat = window.chat

    async def refused(code: str, files: Mapping[str, bytes] | None = None, **more: Any) -> None:
        """The message is refused by its id, so that the window can put its text back."""
        message_id = await window.write(f"Not to arrive: {code}", files, **more)
        told = await window.wait("error")
        equal((told["code"], told["message_id"]), (code, message_id), "what was refused, and why")

    # What a file may be: the whole message is refused for one that is not taken.
    for code, files in {
        "attachment_too_large": {"ok.txt": b"ok", "a.txt": U * (4 * MB + 1)},
        "attachment_total_too_large": {f"{name}.txt": U * (3 * MB) for name in "abc"},
        "attachment_too_many": {f"{number}.txt": b"a" for number in range(11)},
        "attachment_binary": {"a.bin": bytes(range(256))},
        "attachment_unreadable": {"a.pdf": b"%PDF-1.7 and nothing more"},
        "attachment_bad_name": {"notes/..": b"a"},
    }.items():
        await refused(code, files)
    broken: dict[str, Any] = {"attachments": [{"name": "a.txt", "content_b64": "no base64!"}]}
    await refused("attachment_invalid_encoding", **broken)

    # No such chat; the project's folder is gone; the disk does not take it.
    window.chat = "nobody"
    await refused("session_not_found")
    window.chat = chat
    away = j.work.rename(j.work.parent / "away")
    await refused("workspace_missing")
    away.rename(j.work)
    folder = j.data / "sessions" / chat
    folder.chmod(0o500)
    await refused("message_not_saved")
    folder.chmod(0o700)

    # While a turn runs: a message only for a resting chat, and any before the app is replaced.
    await window.write("Count to two.")
    await window.sees("One. ")
    await refused("session_busy", only_if_idle=True)
    held = await window.ask("drain", "drain_result", timeout_s=0, hold_s=600)
    equal((held["drained"], held["running"]), (False, [chat]), "what still runs")
    await refused("daemon_draining")
    j.model.go_on("asked")
    await window.end()
    free = await window.ask("drain", "drain_result", timeout_s=0, hold_s=0)
    equal((free["drained"], free["hold_until"]), (True, None), "the engine let go again")
    await window.write("Go on.")
    await window.sees("Three. ")
    await window.send("drain", timeout_s=60, hold_s=0)
    j.model.go_on("quit soon")
    equal((await window.wait("drain_result"))["drained"], True, "a turn that ends is waited for")
    await window.end()

    await window.say("What does it say?", {"hello.txt": b"hello from a file"})
    holds(j.model.calls[-1].text, "hello from a file", "what the model was told")
    turns = [turn["content"].splitlines()[0] for turn in window.all("user_turn")]
    equal(turns, ["Count to two.", "Go on.", "What does it say?"], "what the person said")
    (row,) = (await window.ask("list_sessions", "session_list"))["sessions"]
    equal(row["title"], "Count to two.", "the chat's name")

    # A chat that was ended for good says so, and takes nothing more.
    await window.ask(
        "cancel", "session_state", lambda m: m["state"] == "cancelled", session_id=chat
    )
    await refused("session_not_running")
