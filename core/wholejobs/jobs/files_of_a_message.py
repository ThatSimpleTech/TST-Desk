"""Files that go with a message."""

from wholejobs import Job, equal, holds, job, say

#: As the model gets a text file: what stands around it, and its size in bytes.
AROUND = "--- attached file: {} ({} bytes) ---\n{}\n--- end of {} ---"


@job("Every text file of a message reaches the model whole, and the chat shows them by name.")
async def files_go_with_a_message(j: Job) -> None:
    files = {
        "beds.txt": "tulips by the gate\n",
        "tools.csv": "tool,how many\nrake,two\ncaña,one\n",
        "empty.txt": "",
    }
    j.model.will(say("Tulips, two rakes and a cane."), say("One.", asked="How many canes?"))
    window = await j.open_chat()
    await window.say("What do I have?", {name: text.encode() for name, text in files.items()})
    fresh = await j.window()
    await fresh.show(window.chat)
    await fresh.say("How many canes?")
    for request in j.model.calls:
        for name, text in files.items():
            whole = AROUND.format(name, len(text.encode()), text, name)
            holds(request.text, whole, f"what the model is told of {name}")
    for each in (window, fresh):
        turn = each.all("user_turn")[0]
        equal(turn["typed"], "What do I have?", "the message in the chat")
        equal([file["name"] for file in turn["attachments"]], list(files), "the files under it")
