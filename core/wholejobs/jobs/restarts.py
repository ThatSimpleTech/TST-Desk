"""The engine is cut off and started again: what a person finds afterwards."""

from typing import Any

from wholejobs import Job, Window, equal, job, lacks, say, true, wait


async def _again(j: Job, window: Window) -> list[dict[str, Any]]:
    """Start the engine and connect the window, which opens no chat yet; the list it gets."""
    await j.start()
    await window.connect()
    await window.greet()
    rows: list[dict[str, Any]] = (await window.ask("list_sessions", "session_list"))["sessions"]
    return rows


async def _once_more(window: Window, text: str, message_id: str) -> None:
    """Send a message again under its old id, as a window does that missed the receipt."""
    more = {"content": text, "message_id": message_id, "timezone": "UTC"}
    await window.ask("user_message", "user_message_accepted", session_id=window.chat, **more)


def _turns(window: Window) -> list[str]:
    """What the person wrote, as the chat shows it to this window."""
    seen = {m["seq"]: m["content"] for m in window.all("user_turn")}
    return [seen[seq] for seq in sorted(seen)]


@job(
    "What was sent while the model worked is there after a hard stop, and waits for the person.",
    may_swap={
        "cost_update": "A chat that is loaded again tells what it has cost so far, while the "
        "engine ends the turn that was cut off. Either can come first."
    },
)
async def waiting_messages_after_a_hard_stop(j: Job) -> None:
    j.model.will(
        say("Hello."),
        say("One. ", wait("never"), "Two.", asked="Count to two."),
        say("Watered.", asked="Water the roses."),
        say("Yes.", asked="Is that all?"),
    )
    window = await j.open_chat()
    await window.say("Hello.")
    first = window.all("user_message_accepted")[0]["message_id"]
    await window.write("Count to two.")
    await window.sees("One. ")
    for text in ("Water the roses.", "Cut the hedge."):
        message_id = await window.write(text)
        await window.wait("user_message_accepted", message_id=message_id)
    await j.saved("One. ")
    await j.engine.kill()
    true((j.data / "port.json").exists(), "the hard stop took the port file away: it was none")

    (row,) = await _again(j, window)
    equal((row["attention"], row["busy"]), ("cut_off", False), "the chat's mark in the list")
    await window.show(window.chat)
    end = window.all("turn_complete")[-1]
    equal(end["error_code"], "interrupted_by_restart", "how the turn that was cut off ended")
    held = window.all("queued_messages")[-1]["messages"]
    texts = ["Water the roses.", "Cut the hedge."]
    equal([message["content"] for message in held], texts, "the messages that wait")
    (row,) = (await window.ask("list_sessions", "session_list"))["sessions"]
    equal(row["attention"], None, "the mark of a chat that was opened")

    # Nothing is sent before the person says so. Then one goes, and one is dropped.
    here = {"session_id": window.chat}
    await window.send("send_queued", queued_id=held[0]["queued_id"], **here)
    await window.end()
    equal(window.answer(), "Watered.", "the answer to the message that had waited")
    left = await window.ask(
        "remove_queued", "queued_messages", queued_id=held[1]["queued_id"], **here
    )
    equal(left["messages"], [], "what still waits")
    # The same message twice, even across a stop, is one message.
    await _once_more(window, "Hello.", first)
    await window.say("Is that all?")
    asked = ["Hello.", "Count to two.", "Water the roses.", "Is that all?"]
    equal(_turns(window), asked, "what the person said")
    lacks(j.model.calls[-1].text, "Cut the hedge.", "what the model was told")
