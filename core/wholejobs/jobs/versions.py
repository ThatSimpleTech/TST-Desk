"""A data folder that an older or a newer version of the app has written."""

import json
from pathlib import Path
from typing import Any

from wholejobs import WOKEN, Job, call, equal, holds, job, say, true

#: What each start writes anew, and the engine's log.
_OF_THE_START = ("logs", "port.json", "starting.json", "tstd.lock")
#: What every row of the list had from the first version on.
_FIRST_FIELDS = ("session_id", "workspace_path", "state", "created_at", "updated_at")


def _kept(folder: Path) -> dict[str, bytes]:
    """Everything the engine keeps for longer than a start."""
    found = {str(p.relative_to(folder)): p for p in sorted(folder.rglob("*")) if p.is_file()}
    return {
        name: path.read_bytes()
        for name, path in found.items()
        if name.split("/")[0] not in _OF_THE_START
    }


@job(
    "Older data opens as it is; a newer version's is only read until a backup of it is made.",
    may_swap=WOKEN,
    long=True,
)
async def data_of_another_version(j: Job) -> None:
    j.model.will(say("They are."), say("It is."), say("Done."))
    window = await j.open_chat()
    chat = window.chat
    await window.say("Are the beds ready?")
    await window.ask("rename_session", "session_list", session_id=chat, title="Beds")
    await j.engine.end()
    await window.closed()

    # An older version kept less of a chat, and had no stamp and no name for the computer.
    # What a version in between wrote, this one does not know: it stays.
    listed = j.data / "sessions.json"
    (row,) = json.loads(listed.read_text())
    old: dict[str, Any] = {name: row[name] for name in _FIRST_FIELDS}
    listed.write_text(json.dumps([{**old, "glow": {"colour": "red"}}]))
    for name in ("data_version.json", "machine-id"):
        (j.data / name).unlink()
    await j.start_again(window)
    (seen,) = (await window.ask("list_sessions", "session_list"))["sessions"]
    equal((seen["session_id"], seen["archived"], seen["starred"]), (chat, False, False), "the row")
    await window.show(chat)
    await window.say("Is the gate shut?")
    await window.ask("set_session_star", "session_list", session_id=chat)
    await window.ask("rename_session", "session_list", session_id=chat, title="Garden")
    await j.engine.end()
    await window.closed()
    (row,) = json.loads(listed.read_text())
    equal((row["title"], row["glow"]), ("Garden", {"colour": "red"}), "the row after a change")
    stamp = json.loads((j.data / "data_version.json").read_text())

    # The same app, but the folder has been used by a newer one since: a newer format, or only
    # a newer version of the app.
    for newer in ({"format": 99}, {"written_by": "99.0.0"}):
        (j.data / "data_version.json").write_text(json.dumps({**stamp, **newer}))
        before = _kept(j.data)
        await j.start_again(window)
        state = await window.ask("get_setup_state", "setup_state")
        true(state["data_written_by"], "the window is not told that the folder is only read")
        await window.show(chat)
        equal(window.answer(), "It is.", "the last answer of the chat that is only read")
        for kind, fields in (
            ("rename_session", {"title": "x"}),
            ("user_message", {"content": "Hello?"}),
            ("delete_session", {}),
        ):
            await window.send(kind, session_id=chat, **fields)
            equal((await window.wait("error"))["code"], "data_read_only", f"{kind} in it")
        await j.engine.end()
        await window.closed()
        now = _kept(j.data)
        changed = sorted(name for name in {*before, *now} if before.get(name) != now.get(name))
        equal(changed, [], "what was written into the folder")

    # Then the person goes on with this version: the folder is copied first.
    await j.start_again(window)
    plan = await window.ask("plan_data_backup", "data_backup_plan")
    true(plan["enough_space"], "there is no room for the backup")
    done = await window.ask("continue_with_backup", "data_backup_done")
    equal((done["ok"], done["error"]), (True, ""), "the backup")
    holds(done["target"], "99.0.0", "where the backup is")
    copied = _kept(Path(done["target"]))
    missing = {name for name in before if copied.get(name) != before[name]}
    # Undo's own store is a second copy of the projects, and may be larger than all the rest.
    undo = {name for name in before if name.startswith("undo/")}
    true(undo, "the chat's commands left nothing for undo, so the next line shows nothing")
    equal(sorted(missing ^ undo), [], "what is not in the backup as it was, or is there of undo's")
    await j.engine.end()
    await window.closed()
    await j.start_again(window)
    state = await window.ask("get_setup_state", "setup_state")
    equal(state["data_written_by"], None, "whose folder it is after the backup")
    await window.show(chat)
    await window.say("Water them.")
    equal(window.answer(), "Done.", "the next answer")


@job(
    "A safety setting only a newer version knows closes what it is about, and the person is told.",
    may_swap=WOKEN,
)
async def safety_setting_of_a_newer_version(j: Job) -> None:
    j.put("notes.txt", "hello\n")
    j.model.will(
        call("shell", command="cat notes.txt"),
        say("It says hello."),
        call("shell", command="cat notes.txt", asked="Once more."),
        say("Still hello."),
    )
    window = await j.open_chat()
    # With the shipped settings a command that only reads runs without a question.
    await window.say("What do the notes say?")
    equal(window.all("approval_request"), [], "the questions before a command that only reads")
    await j.engine.end()
    await window.closed()
    settings = j.data / "config.yaml"
    known = settings.read_text()
    holds(known, "\nshell:\n", "the settings")
    settings.write_text(known.replace("\nshell:\n", "\nshell:\n  brand_new_lock: true\n", 1))
    stamp = json.loads((j.data / "data_version.json").read_text())
    (j.data / "data_version.json").write_text(json.dumps({**stamp, "written_by": "99.0.0"}))
    # First the folder is only read; then the person goes on with this version.
    for going_on in (False, True):
        await j.start_again(window)
        state = await window.ask("get_setup_state", "setup_state")
        equal(len(state["config_fail_closed"]), 1, "how many things the window says are closed")
        told = state["config_fail_closed"][0]
        for part in ("shell.brand_new_lock", "99.0.0", "without asking"):
            holds(told, part, "what is told of the unknown setting")
        if not going_on:
            await window.ask("plan_data_backup", "data_backup_plan")
            done = await window.ask("continue_with_backup", "data_backup_done")
            true(done["ok"], f"the backup: {done['error']}")
            await j.engine.end()
            await window.closed()
    await window.show(window.chat)
    await window.write("Once more.")
    await window.approve()
    await window.end()
    equal(window.answer(), "Still hello.", "the answer after the leave")
