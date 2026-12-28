"""What a project says of itself: its AGENTS.md, and what was remembered of it."""

from wholejobs import Job, equal, holds, job, lacks, say

AGENTS, MEMORY = "AGENTS.md", ".tst/memory/MEMORY.md"
RULE, FACT = "Write every number as a word.", "The oven door sticks."


@job("A project's own instructions and memory reach the model once the person trusts the folder.")
async def project_words_reach_the_model(j: Job) -> None:
    j.put(AGENTS, f"{RULE}\n")
    j.put(MEMORY, f"# Kitchen\n\n- {FACT}\n")
    j.model.will(say("I do not know."), say("Two."), say("Still two."))
    window = await j.open_chat()
    await window.say("How many ovens are there?")
    for words in (RULE, FACT):
        lacks(j.model.calls[-1].text, words, "what the model is told before the person said yes")
    (card,) = window.all("folder_trust_local")
    shown = {file["path"]: file["sha256"] for file in card["files"]}
    equal(sorted(shown), [MEMORY, AGENTS], "the files the card asks about")
    yes = {"session_id": window.chat, "trust": True, "shown": shown}
    told = await window.ask("decide_folder_trust", "boundary_update", **yes)
    equal(told["folder_trust"], None, "what is still asked after a yes")
    # From the next message on, and in the next chat, too.
    await window.say("And now?")
    await window.new_chat()
    await window.say("How many are there?")
    for request in j.model.calls[1:]:
        for words in (RULE, FACT):
            holds(request.text, words, "what the model is told")
