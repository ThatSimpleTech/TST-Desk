"""Files of the data folder that are damaged when the engine starts."""

from wholejobs import Job, equal, holds, job, say, true

NO_TEXT = b"\xff\xfe\x00bad\x80"


@job("A damaged file costs what stood in it and no more: the app starts, and the rest goes on.")
async def damaged_files(j: Job) -> None:
    j.model.will(
        say("Red, ", "green, ", "blue, ", "white."),
        say("The beds are ready."),
        say("It is open."),
        say("And black.", asked="Which one is missing?"),
        say("I shut it.", asked="Shut it."),
    )
    window = await j.open_chat()
    colours = window.chat
    await window.say("Which colours?")
    beds = await window.new_chat()
    await window.say("Are the beds ready?")
    gate = await window.new_chat()
    await window.say("Is the gate open?")
    await window.ask("set_session_star", "session_list", session_id=beds)
    await window.ask("set_workspace_pin", "setup_state", path=str(j.work), pinned=True)
    await j.engine.end()
    await window.closed()

    # The list of chats is cut off in the middle, the small settings are junk.
    rows = (j.data / "sessions.json").read_bytes()
    (j.data / "sessions.json").write_bytes(rows[: len(rows) // 2])
    for name in ("session_stars.yaml", "workspace_pins.yaml"):
        true((j.data / name).is_file(), f"there is no {name} to damage")
        (j.data / name).write_text("- [no: list\n")
    for name in (
        *("remote-devices.yaml", "computers.yaml", "device-trust.yaml", "phone-permissions.yaml"),
        *("machine-id", "data_version.json", "port.json", "starting.json", "remote-token"),
    ):
        (j.data / name).write_bytes(NO_TEXT)
    # One chat's messages: a kind from another version, one missing, the last one cut off.
    chats = j.data / "sessions"
    log = chats / colours / "events.jsonl"
    lines = log.read_text().splitlines(keepends=True)
    (green,) = [i for i, line in enumerate(lines) if '"green, "' in line]
    (blue,) = [i for i, line in enumerate(lines) if '"blue, "' in line]
    lines[green] = lines[green].replace('"assistant_delta"', '"assistant_glow"')
    lines[blue] = ""
    log.write_text("".join(lines) + '{"type": "assistant_del')
    # What the model knows of the second chat is cut off; the third one's small files are junk.
    memory = chats / beds / "conversation.json"
    memory.write_bytes(memory.read_bytes()[:200])
    (chats / gate / "queued.json").write_text('[{"id":')
    for name in ("accepted_ids.txt", "artifacts.json", "mcp_tools.json", "meta.json"):
        (chats / gate / name).write_bytes(NO_TEXT)

    await j.start()
    await window.connect()
    await window.greet()
    (told,) = window.all("store_recovered")
    equal(told["store"], "sessions", "what was damaged")
    kept = (j.data / told["kept_as"]).read_bytes()
    equal(kept, rows[: len(rows) // 2], "the damaged list, which is kept beside the new one")
    listed = (await window.ask("list_sessions", "session_list"))["sessions"]
    titles = {row["session_id"]: row["title"] for row in listed}
    names = {colours: "Which colours?", beds: "Are the beds ready?", gate: "Is the gate open?"}
    equal(titles, names, "the list of chats")
    state = await window.ask("get_setup_state", "setup_state")
    equal((state["pinned_workspaces"], state["remote_devices"]), ([], []), "pins and phones")

    # The gaps have a place of their own, and the chat goes on after them.
    new = await j.window()
    await new.show(colours)
    true(new.all("store_recovered"), "a second window is not told of the damage")
    gaps = [m["kind"] for m in new.all("event_unreadable")]
    equal(gaps, ["assistant_glow", ""], "what is told of the messages that cannot be read")
    seqs = [m["seq"] for m in new.of_chat()]
    equal(seqs, list(range(1, len(seqs) + 1)), "the numbers of the chat's messages")
    equal(new.answer(), "Red, white.", "what is left of the answer")
    await new.say("Which one is missing?")
    holds(j.model.calls[-1].text, "Red, green, blue, white.", "what the model still knows")

    # Without its memory a chat can be read, and says why it takes no message.
    await new.show(beds)
    equal(new.answer(), "The beds are ready.", "the answer in the chat without its memory")
    await new.write("Are you sure?")
    refused = await new.wait("error")
    equal(refused["code"], "session_not_running", "writing in a chat without its memory")
    await new.show(gate)
    equal(new.answer(), "It is open.", "the answer in the third chat")
    await new.say("Shut it.")

    # Told once: the next start finds nothing damaged.
    await j.engine.end()
    await j.start()
    last = await j.window()
    await last.ask("list_sessions", "session_list")
    true(not last.all("store_recovered"), "a damage that was mended is told again")
