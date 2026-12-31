"""Files of the data folder that are damaged when the engine starts."""

import json
import shutil
from collections.abc import Sequence
from itertools import groupby

from wholejobs import KEY, WOKEN, Job, equal, holds, job, say, true, wait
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
        say("Quite sure.", asked="Are you sure?"),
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
    (told,) = [m for m in window.all("store_recovered") if m["store"] == "sessions"]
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
    seqs = new.numbers()
    equal(seqs, list(range(1, len(seqs) + 1)), "the numbers of the chat's messages")
    equal(new.answer(), "Red, white.", "what is left of the answer")
    await new.say("Which one is missing?")
    holds(j.model.calls[-1].text, "Red, green, blue, white.", "what the model still knows")

    # What the model knew is made again from the chat's log, and the chat says so.
    await new.show(beds)
    equal(new.answer(), "The beds are ready.", "the answer in the chat without its memory")
    (made,) = new.all("chat_recovered")
    kept = (chats / beds / made["kept_as"]).read_bytes()
    equal((made["lost"], len(kept)), ("conversation", 200), "what the chat says of its memory")
    await new.say("Are you sure?")
    for words in ("Are the beds ready?", "The beds are ready."):
        holds(j.model.calls[-1].text, words, "what the model is told of the chat again")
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


@job(
    "Damaged settings are kept, and the app runs on the last good ones until they are taken back.",
    may_swap=WOKEN,
)
async def damaged_settings_are_kept(j: Job) -> None:
    window = await j.window()
    await window.add_model(KEY)
    await window.ask("set_voice", "setup_state", enabled=True)
    await j.engine.end()
    await window.closed()
    # Undamaged first: a switch stands as the person has left it.
    await j.start_again(window)
    state = window.all("setup_state")[-1]
    equal((state["voice_enabled"], state["config_error"]), (True, None), "the voice, once more")
    await j.engine.end()
    await window.closed()

    settings = j.data / "config.yaml"
    good = settings.read_bytes()
    damaged = good + b"\nmy own note: [half\n"
    settings.write_bytes(damaged)
    await j.start_again(window)
    state = window.all("setup_state")[-1]
    runs_on = (state["config_running_on"], state["voice_enabled"])
    equal(runs_on, ("last_good", True), "what the app runs on")
    holds(str(state["config_error"]), "config.yaml", "what is told of the damage")
    equal(settings.read_bytes(), damaged, "the damaged settings before the person has said a word")
    state = await window.ask("restore_last_good_config", "setup_state")
    equal(state["config_error"], None, "what is told when the last good ones are back")
    equal(settings.read_bytes(), good, "the settings")
    kept = [path.read_bytes() for path in j.data.glob("config.yaml.damaged-*")]
    equal(kept, [damaged], "the damaged settings, kept beside them")


@job(
    "A small file that is damaged is kept beside the new one, and a window is told of it.",
    may_swap=WOKEN,
)
async def damaged_small_files_are_kept(j: Job) -> None:
    j.model.will(say("Yes."))
    window = await j.open_chat()
    await window.say("Is the gate shut?")
    marks: dict[str, object] = {"glow": False, "agent_cursor": True, "show_on_real_display": False}
    #: Each file, and the click that writes it.
    clicks: dict[str, tuple[str, str, dict[str, object]]] = {
        "session_stars.yaml": ("set_session_star", "session_list", {"session_id": window.chat}),
        "workspace_pins.yaml": (
            "set_workspace_pin", "setup_state", {"path": str(j.work), "pinned": True},
        ),
        "approvals.yaml": ("set_skip_all_approvals", "setup_state", {"enabled": True}),
        "memory.yaml": ("set_load_global_memory", "setup_state", {"enabled": True}),
        "coworker.yaml": ("set_coworker", "setup_state", {"enabled": False}),
        "cu-indicators.yaml": ("set_cu_indicators", "setup_state", marks),
    }  # fmt: skip

    async def click_them_all() -> None:
        for kind, answer, fields in clicks.values():
            await window.ask(kind, answer, **fields)

    await click_them_all()
    await j.engine.end()
    await window.closed()
    damaged = {}
    for name in clicks:
        whole = (j.data / name).read_bytes()
        # Between two lines: a chat's id with something in its middle is none for `compare`.
        line = whole.index(b"\n") + 1
        damaged[name] = whole[:line] + NO_TEXT + whole[line:]
        (j.data / name).write_bytes(damaged[name])
    await j.start_again(window)
    await click_them_all()
    # At the latest a window that comes now is told.
    late = await j.window()
    told = {m["kept_as"] for each in (window, late) for m in each.all("store_recovered")}
    kept = {
        name: [p.name for p in j.data.glob(f"{name}?*") if p.read_bytes() == bytes_]
        for name, bytes_ in damaged.items()
    }
    lost = [name for name in clicks if len(kept[name]) != 1]
    true(not lost, f"nothing is left of the damaged {', '.join(lost)}")
    untold = [name for name in clicks if not told & set(kept[name])]
    true(not untold, f"no window is told of the damaged {', '.join(untold)}")


#: Three signs that end a line for some programs, and none in a chat's file.
LINES = "one\u2028two\u2029three\u0085four"


@job(
    "What was said comes back letter for letter after a restart, with every sign for a new line.",
    may_swap=WOKEN,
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
    came = new.turns()
    said = [([question], answer) for question, answer in zip(asked, told, strict=True)]
    equal(came[0], said[0], "the first turn after a restart")
    lost = new.all("event_unreadable")
    true(not lost, "messages cannot be read after a restart")
    equal(came, said, "every turn after a restart")


@job("A card of the Code page that is damaged is told by its name, and the others are there.")
async def damaged_card_beside_good_ones(j: Job) -> None:
    cards = j.data / "code-feed" / "cards"
    cards.mkdir(parents=True)
    for name in ("beds", "gate", "pond"):
        (cards / f"{name}.json").write_text(json.dumps({"format": 1, "id": name, "title": name}))
    damaged = {"a-half.json": b'{"format": 1, "id": "a-h', "fence.json": NO_TEXT, "z.json": b"[]"}
    for name, holds_now in damaged.items():
        (cards / name).write_bytes(holds_now)
    window = await j.window()
    feed = await window.ask("get_code_feed", "code_feed")
    equal([card["id"] for card in feed["cards"]], ["beds", "gate", "pond"], "the cards")
    told = sorted(row["file"] for row in feed["problems"])
    equal(told, sorted(f"cards/{name}" for name in damaged), "the files that are told as damaged")
    # Mended while the page is open: it is there without a question.
    (cards / "fence.json").write_text('{"format": 1, "id": "fence", "title": "fence"}')
    feed = await window.wait("code_feed", fits=lambda m: "fence" in str(m["cards"]))
