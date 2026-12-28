"""The engine is cut off and started again: what a person finds afterwards."""

from typing import Any

from wholejobs import WOKEN, Job, Window, equal, job, lacks, say, true, wait


async def _again(j: Job, window: Window) -> list[dict[str, Any]]:
    """Start the engine and connect the window, which opens no chat yet; the list it gets."""
    await j.start_again(window)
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
    may_swap=WOKEN,
)
async def waiting_messages_after_a_hard_stop(j: Job) -> None:
    j.model.will(
        say("Hello."),
        say("One. ", wait("never"), "Two.", asked="Count to two."),
        say("Watered.", asked="Water the roses."),
        say("Yes.", asked="Is that all?"),
        say("Really.", asked="Really?"),
    )
    window = await j.open_chat()
    await window.say("Hello.")
    first = window.all("user_message_accepted")[0]["message_id"]
    await window.write("Count to two.")
    await window.sees("One. ")
    texts = ["Water the roses.", "Cut the hedge."]
    waiting = [await window.write(text) for text in texts]
    for message_id in waiting:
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

    # The dropped one stands in no chat and no queue. After another stop it is still known.
    await j.saved("Is that all?")
    await j.engine.kill()
    await _again(j, window)
    await window.show(window.chat)
    await _once_more(window, "Cut the hedge.", waiting[1])
    await window.say("Really?")
    equal(_turns(window), [*asked, "Really?"], "what the person said, after another stop")


@job(
    "A hard stop in an answer longer than what the chat's file keeps leaves the chat cut off, too.",
    may_swap=WOKEN,
    known_fault={
        "nothing says that the long answer was cut off": "The file keeps the newest 10,000 "
        "messages. One long answer pushes out the one with which its turn began, and without it "
        "the engine takes the turn for one that is over. In every run."
    },
)
async def long_answer_is_cut_off(j: Job) -> None:
    numbers = [f"{number} " for number in range(11_000)]
    j.model.will(say(*numbers, wait("never"), "never said"), say("Here.", asked="Go on."))
    window = await j.open_chat()
    await window.write("Count very far.")
    await window.sees(numbers[-1])
    await j.saved(numbers[-1])
    await j.engine.kill()
    kept = (j.data / "sessions" / window.chat / "events.jsonl").read_text("utf-8")
    lacks(kept, "Count very far.", "the chat's file, so the answer was too short for this job")
    (row,) = await _again(j, window)
    await window.show(window.chat, window.last_seq() + 1)
    told = row["attention"], [end["error_code"] for end in window.all("turn_complete")]
    if true(told != (None, []), "nothing says that the long answer was cut off"):
        right = "cut_off", ["interrupted_by_restart"]
        equal(told, right, "the chat's mark in the list, and how its turn ended")
    equal(row["busy"], False, "whether the chat is at work")
    await window.say("Go on.")
    equal(window.answer(), "Here.", "the next answer")
