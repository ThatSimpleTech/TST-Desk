"""Files of the data folder that are damaged when the engine starts."""

import json
import shutil
from collections.abc import Sequence
from itertools import groupby

from wholejobs import WOKEN, Job, Window, equal, holds, job, say, true, wait
from wholejobs.engine import EngineError

NO_TEXT = b"\xff\xfe\x00bad\x80"


def _lines_of(lines: Sequence[str], text: str) -> list[int]:
    """Which lines of a chat's file hold this text of an answer, in as many pieces as it came."""
    pieces = [json.loads(line).get("delta") or "" for line in lines]
    begins = "".join(pieces).index(text)
    found, at = [], 0
    for number, piece in enumerate(pieces):
        if piece and at < begins + len(text) and at + len(piece) > begins:
            found.append(number)
        at += len(piece)
    return found


@job(
    "A damaged file costs what stood in it and no more: the app starts, and the rest goes on.",
    may_swap=WOKEN,
)
async def damaged_files(j: Job) -> None:
    j.model.will(
        # The window has each word before the next one is said, so no two are one message.
        say("Red, ", wait("Red, "), "green, ", wait("green, "), "blue, ", wait("blue, "), "white."),
        say("The beds are ready."),
        say("It is open."),
        say("And black.", asked="Which one is missing?"),
        say("I shut it.", asked="Shut it."),
    )
    window = await j.open_chat()
    colours = window.chat
    await window.write("Which colours?")
    for word in ("Red, ", "green, ", "blue, "):
        await window.sees(word)
        j.model.go_on(word)
    await window.end()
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
    green, blue = _lines_of(lines, "green, "), _lines_of(lines, "blue, ")
    for number in green:
        lines[number] = lines[number].replace('"assistant_delta"', '"assistant_glow"')
    for number in blue:
        lines[number] = ""
    log.write_text("".join(lines) + '{"type": "assistant_del')
    # What the model knows of the second chat is cut off; the third one's small files are junk.
    memory = chats / beds / "conversation.json"
    memory.write_bytes(memory.read_bytes()[:200])
    (chats / gate / "queued.json").write_text('[{"id":')
    for name in ("accepted_ids.txt", "artifacts.json", "mcp_tools.json", "meta.json"):
        (chats / gate / name).write_bytes(NO_TEXT)

    await j.start_again(window, colours, beds, gate)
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
    gaps = [kind for kind, _ in groupby(m["kind"] for m in new.all("event_unreadable"))]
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


@job(
    "Whatever one of its files holds, the app starts and lists its chats.",
    known_fault={
        "the app cannot be used with: bytes in the list of chats, bytes in the stars, bytes in the "
        "pinned folders, bytes in the phone's address, bytes in the settings, a phone's address "
        "that is not there, newer data and no name, no list of chats.": "One file of the "
        "settings with bytes that are no text ends the start, and the next one, too: the person "
        "has no app until somebody takes the file away. So does a saved address for the phone that "
        "this computer does not have at the moment, and a newer version's folder without a name "
        "for the computer. Without the list the chats are gone from it, though their folders are "
        "there. In every run."
    },
    long=True,
)
async def app_starts_with_any_file(j: Job) -> None:
    j.model.will(say("They are."))
    window = await j.open_chat()
    chat = window.chat
    await window.say("Are the beds ready?")
    await window.ask("set_session_star", "session_list", session_id=chat)
    await window.ask("set_workspace_pin", "setup_state", path=str(j.work), pinned=True)
    await j.engine.end()
    await window.closed()
    away = (
        b"enabled: true\nlast_bind: 100.64.1.2\nlast_port: 0\n"  # of this network, not of this box
    )
    newer = b'{"format": 99, "written_by": "99.0.0"}'
    cases: dict[str, dict[str, bytes | None]] = {
        "bytes in the list of chats": {"sessions.json": NO_TEXT},
        "bytes in the stars": {"session_stars.yaml": NO_TEXT},
        "bytes in the pinned folders": {"workspace_pins.yaml": NO_TEXT},
        "bytes in the phone's address": {"remote-attach.yaml": NO_TEXT},
        "bytes in the settings": {"config.yaml": NO_TEXT},
        "a phone's address that is not there": {"remote-attach.yaml": away},
        "newer data and no name": {"data_version.json": newer, "machine-id": None},
        "no list of chats": {"sessions.json": None},
    }
    whole = j.data.rename(j.data.parent / "whole")
    failed = []
    for what, change in cases.items():
        shutil.rmtree(j.data, ignore_errors=True)
        shutil.copytree(whole, j.data)
        for name, holds_now in change.items():
            if holds_now is None:
                (j.data / name).unlink()
            else:
                (j.data / name).write_bytes(holds_now)
        try:
            await j.start()
        except EngineError:
            failed.append(what)
            continue
        fresh = await j.window()
        rows = (await fresh.ask("list_sessions", "session_list"))["sessions"]
        if [row["session_id"] for row in rows] != [chat]:
            failed.append(what)
        await j.engine.end()
        await fresh.closed()
    shutil.rmtree(j.data)
    whole.rename(j.data)
    await j.start()
    true(not failed, f"the app cannot be used with: {', '.join(failed)}.")


#: Three signs that end a line for some programs, and none in a chat's file.
LINES = "one\u2028two\u2029three\u0085four"


def _turns(window: Window) -> list[tuple[str, str]]:
    """Each turn of the chat as the window has it: what the person said, what the model said."""
    turns, asked, told = [], "", ""
    for message in window.of_chat():
        if message["type"] == "user_turn":
            asked += message["content"]
        elif message["type"] == "assistant_delta":
            told += message["delta"]
        elif message["type"] == "turn_complete":
            turns.append((asked, told))
            asked = told = ""
    return turns


@job(
    "What was said comes back letter for letter after a restart, with every sign for a new line.",
    may_swap=WOKEN,
    known_fault={
        "messages cannot be read after a restart": "The engine cuts the chat's file into "
        "lines at three signs that stand in the text (U+2028, U+2029, U+0085). Each message with "
        "one of them is lost at the next start, the person's and the model's. In every run."
    },
)
async def every_letter_comes_back(j: Job) -> None:
    asked = ["Mind\tevery \u00f1 and \u5b57.", f"Keep my lines: {LINES}"]
    told = ['Tabs\tand\r\nquotes "\\" and a bell \x07 and \U0001f331. ', LINES]
    j.model.will(*map(say, told))
    window = await j.open_chat()
    for question, answer in zip(asked, told, strict=True):
        await window.say(question)
        equal(window.answer(), answer, "the answer")
    await j.engine.end()
    await window.closed()
    await j.start_again(window)
    new = await j.window()
    await new.show(window.chat)
    came = _turns(new)
    equal(came[0], (asked[0], told[0]), "the first turn after a restart")
    lost = new.all("event_unreadable")
    true(not lost, "messages cannot be read after a restart")
    equal(came, list(zip(asked, told, strict=True)), "every turn after a restart")
