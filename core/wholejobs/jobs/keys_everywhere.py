"""A key or a password never shows, wherever it comes from."""

from wholejobs import Job, call, equal, holds, job, lacks, say, true

#: Shaped like keys, and none. In two parts, so that nobody's search for lost keys finds them here.
TYPED = "sk-or-" + "v1-" + "aa11bb22cc33dd44" * 4
SAID = "sk-or-" + "v1-" + "55ee66ff77008899" * 4
READ = "sk-or-" + "v1-" + "0a1b2c3d4e5f6071" * 4
IN_PIECES = "sk-or-" + "v1-" + "9f8e7d6c5b4a3928" * 4
#: The key for the model's server, in a form that no list of forms knows.
SAVED = "Zq7Rt2Lm9Xw4.Bv6Nc3Hk8Pd5"
LINK = "https://ann:open-sesame-77@example.org/plan"


def _files_with(j: Job, key: str) -> list[str]:
    """The files of the data folder in which the key can be read."""
    paths = [path for path in sorted(j.data.rglob("*")) if path.is_file()]
    return [path.name for path in paths if key.encode() in path.read_bytes()]


@job(
    "A key shows in no message, title, search or file, whoever wrote it; only the model is told.",
    known_fault={
        "can still be read: the key in pieces, the key that was saved, most of the typed key, in "
        "the chat's name.": "A key that the model says in small pieces, as models "
        "do, is not hidden: each piece is looked at alone. It can be read whole on the screen, and "
        "stands whole in the search index. Nor is the key that the person saved for the model, "
        "when its form is none of those that are known. And the chat's name is cut to 60 letters "
        "before keys are looked for: on the disk it keeps the first 50 of a typed key's 73. All "
        "three in every run."
    },
)
async def key_shows_nowhere(j: Job) -> None:
    j.put("notes.txt", f"door: green\nkey: {READ}\n")
    j.model.will(
        say("I will not repeat it."),
        say(f"It is {SAID}, and the plan is at {LINK}."),
        call("fs_read", path="notes.txt"),
        say("The door is green."),
        say(
            "It is ", *(IN_PIECES[i : i + 12] for i in range(0, len(IN_PIECES), 12)), " all right."
        ),
        say(f"I am called with {SAVED} each time."),
    )
    window = await j.open_chat(SAVED)
    holds(str(j.keys()), SAVED, "what is in the key store")
    lacks(str(window.messages), SAVED, "what the window was sent after the key was saved")
    equal(_files_with(j, SAVED), [], "the files with the key that was saved")
    await window.say(f"My key is {TYPED} and nobody else's.")
    holds(j.model.calls[-1].text, TYPED, "what the model was told")
    await window.say("What is yours?")
    equal(
        window.answer(),
        "It is [REDACTED], and the plan is at https://ann:[REDACTED]@example.org/plan.",
        "the answer",
    )
    await window.say("Read my notes.")
    (row,) = (await window.ask("list_sessions", "session_list"))["sessions"]
    equal(row["title"], "My key is [REDACTED]", "the chat's name")
    found = await window.ask("search_sessions", "session_search_results", query="nobody else")
    shown = "My key is [REDACTED] and nobody else's."
    equal([hit["snippet"] for hit in found["hits"]], [shown], "what the search shows")
    again = await j.window()
    await again.show(window.chat)
    for key in (TYPED, SAID, READ, "open-sesame-77"):
        for each in (window, again):
            lacks(str(each.messages), key, f"what window {each.number} was sent")
        # What the model is told stands in one file, as the person, the tool or the model said it.
        equal(_files_with(j, key), ["conversation.json"], f"the files with {key[:12]}...")

    await window.say("Say it again, slowly.")
    slowly = window.answer()
    await window.say("What are you called with?")
    open_ones = {
        "the key in pieces": IN_PIECES in slowly,
        "the key that was saved": SAVED in window.answer(),
        "most of the typed key, in the chat's name": "sessions.json" in _files_with(j, TYPED[:40]),
    }
    told = ", ".join(what for what, so in open_ones.items() if so)
    true(not told, f"can still be read: {told}.")
    for key in (IN_PIECES, SAVED):
        equal(_files_with(j, key), ["conversation.json"], f"the files with {key[:12]}...")
