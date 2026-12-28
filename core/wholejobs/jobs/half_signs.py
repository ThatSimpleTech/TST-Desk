"""Half a sign: what is left of a picture in a text when it is cut in the middle.

Many programs keep such a sign as two numbers, so a text that is cut, or a message that comes in
pieces, can hold one of them alone. JSON can say that (``\\ud83c``), and no file or line can.
"""

import contextlib
import json
import os

from wholejobs import WOKEN, Job, JobFailed, Window, call, equal, holds, job, say, true

FIRST, SECOND = "\ud83c", "\udf31"
#: What stands in its place.
UNKNOWN = "\ufffd"


async def _is_answered(window: Window, text: str) -> bool:
    """Write this and see whether an answer comes. That a chat has broken down no window is told."""
    await window.write(text)
    with contextlib.suppress(JobFailed):
        return not (await window.end(15))["failed"]
    # The last list was sent while the chat broke down, and has it at work or not by chance.
    await window.ask("list_sessions", "session_list")
    return False


@job(
    "A message with half a sign in it is answered, and so is a chat that has one from before.",
    may_swap=WOKEN,
    known_fault={
        "the chat takes no more messages after half a sign": "Half a sign cannot be written to a "
        "file, so the chat breaks down at the message, without a word.",
        "a chat with half a sign from before answers nothing": "It stays in what the model is "
        "told, and no request with it can be sent: each turn fails, after a restart, too.",
        "what lies between never came": "The message with half a sign has its number in the chat "
        "and is never sent.",
    },
)
async def half_a_sign_is_taken(j: Job) -> None:
    j.model.when(lambda _: True, say("Yes."), always=True)
    window = await j.open_chat()
    await window.say("Hello.")  # and so the chat has a name without one
    text = f"Is this {FIRST} a leaf?"
    shown = text.replace(FIRST, UNKNOWN)
    good = await _is_answered(window, text) and await _is_answered(window, "Are you there?")
    if true(good, "the chat takes no more messages after half a sign"):
        said = [m["content"] for m in window.all("user_turn")]
        equal(said, ["Hello.", shown, "Are you there?"], "what the person said")
        holds(j.model.calls[-1].text, shown, "what the model was told")
    # As an older app has left it: the message is in what the model is told, as it was.
    await j.saved()
    await j.engine.end()
    await window.closed()
    memory = j.data / "sessions" / window.chat / "conversation.json"
    told = json.loads(memory.read_text("utf-8"))
    for message in told:
        if message["role"] == "user" and "a leaf?" in str(message["content"]):
            message["content"] = text
    memory.write_text(json.dumps(told))
    await j.start_again(window)
    await window.show(window.chat, window.last_seq() + 1)
    good = await _is_answered(window, "Are you still there?")
    true(good, "a chat with half a sign from before answers nothing")


@job(
    "Half a sign in an answer of the model does not end the chat.",
    known_fault={
        "nothing more comes of a chat after half a sign from the model": "The line of messages to "
        "each window that shows the chat breaks at that piece. The turn goes on, and no window "
        "hears its end."
    },
)
async def half_a_sign_from_the_model(j: Job) -> None:
    # A server that cuts its text without looking sends one sign as two halves.
    j.model.when(lambda r: "Draw a" in r.new, say("A leaf: ", FIRST, SECOND, "."), always=True)
    j.model.when(lambda _: True, say("Yes."), always=True)
    window = await j.open_chat()
    good = await _is_answered(window, "Draw a leaf.")
    if true(good, "nothing more comes of a chat after half a sign from the model"):
        holds(window.answer(), "A leaf: ", "the answer")
        await window.say("Are you there?")
        equal(window.answer(), "Yes.", "the next answer")


@job(
    "Half a sign in the name of a chat does not take the list of chats away.",
    known_fault={
        "list_sessions and was told the error internal_error": "The name is kept as it is, and no "
        "list with it can be sent: no window shows its chats any more, after a restart neither."
    },
)
async def half_a_sign_in_a_name(j: Job) -> None:
    j.model.will(say("Yes."))
    window = await j.open_chat()
    await window.say("Is this a leaf?")
    await window.send("rename_session", session_id=window.chat, title=f"A {FIRST} leaf")
    (row,) = (await window.ask("list_sessions", "session_list"))["sessions"]
    true(FIRST not in row["title"], "the list has half a sign in it")


@job(
    "Half a sign in what the model writes down does not end the chat.",
    known_fault={
        "nothing more comes of a chat after half a sign from the model": "The step is in what the "
        "model is told, and no request with it can be sent: each turn fails."
    },
)
async def half_a_sign_in_a_step(j: Job) -> None:
    write = call("fs_write", path="leaf.txt", content=f"A {FIRST} leaf\n")
    j.model.when(lambda r: "Write it" in r.new, write, always=True)
    j.model.when(lambda _: True, say("Done."), always=True)
    window = await j.open_chat()
    good = await _is_answered(window, "Write it down.")
    if true(good, "nothing more comes of a chat after half a sign from the model"):
        equal(j.read("leaf.txt"), f"A {UNKNOWN} leaf\n", "the file")
        await window.say("Are you there?")
        equal(window.answer(), "Done.", "the next answer")


@job(
    "A file whose name is no text does not keep the chats of its folder from an answer.",
    known_fault={
        "no chat of the folder answers": "The model is told the names of the files in the folder, "
        "and one that is no text cannot be written down: each turn in it fails at once."
    },
)
async def file_name_that_is_no_text(j: Job) -> None:
    # As an old program or an old archive leaves it, with the letters of another alphabet.
    os.close(os.open(os.fsencode(j.work) + b"/caf\xe9.txt", os.O_CREAT | os.O_WRONLY, 0o644))
    j.model.when(lambda r: "Look what" in r.new, call("fs_list", path="."), always=True)
    j.model.when(lambda _: True, say("Done."), always=True)
    window = await j.open_chat()
    if true(await _is_answered(window, "Look what is here."), "no chat of the folder answers"):
        (found,) = window.all("tool_result")
        holds(found["output"], f"caf{UNKNOWN}.txt", "what is in the folder")
