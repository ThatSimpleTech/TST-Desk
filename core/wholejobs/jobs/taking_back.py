"""The person takes something back: a message that was wrong, or what was done to the files."""

from wholejobs import Job, call, ending, equal, holds, job, lacks, say, todo

STEP = "Greet the evening"
CHECK = "test -s new.txt"


@job("A message that was changed later stands in the place of the old one, for the model, too.")
async def message_is_changed(j: Job) -> None:
    j.model.will(
        say("A lemon cake."),
        say("Twelve lemons."),
        say("An apple cake."),
        say("Nine apples.", asked="How many?"),
    )
    window = await j.open_chat()
    await window.say("Which cake shall I bake? I like lemons.")
    await window.say("How many of them do I need?")
    here = {"session_id": window.chat}
    changed = "Which cake shall I bake? I like apples."
    reset = await window.ask(
        "fork_from", "conversation_reset", user_index=0, content=changed, **here
    )
    equal((reset["user_index"], reset["content"]), (0, changed), "what the window is told")
    await window.end()
    equal(window.answer(), "An apple cake.", "the answer to the changed message")
    await window.say("How many?")
    for request in j.model.calls[2:]:
        holds(request.text, "I like apples.", "what the model is asked after the change")
        for gone in ("I like lemons.", "A lemon cake.", "How many of them", "Twelve lemons."):
            lacks(request.text, gone, "what the model is asked after the change")
    fresh = await j.window()
    await fresh.show(window.chat)
    equal(fresh.answer(), "Nine apples.", "the last answer in a new window")


@job("Undo puts the files back as they were before the message, also those that were not there.")
async def files_are_put_back(j: Job) -> None:
    j.put("notes.txt", "hello\n")
    j.repository()
    j.model.will(
        todo((STEP, "in_progress"), goal="An evening greeting"),
        call("fs_read", path="notes.txt"),
        call("fs_edit", path="notes.txt", old_string="hello", new_string="good evening"),
        call("fs_write", path="new.txt", content="new\n"),
        call("shell", command=CHECK),
        *ending(STEP, CHECK, "Both are done."),
    )
    window = await j.open_chat()
    await window.say("Greet the evening in notes.txt, and write new.txt.", approving=True)
    # The person writes into the project, too: that is theirs.
    mine = j.put("mine.txt", "mine\n")
    turn = {"session_id": window.chat, "turn_id": window.all("user_turn")[0]["turn_id"]}
    plan = await window.ask("preview_restore_files", "files_restore_preview", **turn)
    told = {file["path"]: file["change"] for file in plan["files"]}
    equal(told, {"notes.txt": "modify", "new.txt": "delete"}, "what the undo is going to do")
    done = await window.ask("restore_files", "files_restored", plan_id=plan["plan_id"], **turn)
    equal((done["restored"], done["removed"]), (["notes.txt"], ["new.txt"]), "what it did")
    equal(j.files(), {"notes.txt": b"hello\n", mine.name: b"mine\n"}, "the files after the undo")
