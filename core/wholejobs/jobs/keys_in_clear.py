"""A key in what is no answer: on a card, in a command's output, in thoughts, steps and settings."""

from collections.abc import Mapping

from wholejobs import (
    KEY,
    Job,
    Window,
    call,
    ending,
    equal,
    holds,
    job,
    leaks,
    say,
    think,
    todo,
    together,
    wait,
)

#: What stands in place of a key.
GONE = "[REDACTED]"


def _key(letters: str) -> str:
    """Shaped like a key, and none. In two parts, so that nobody's search for lost keys finds it."""
    return "sk-or-" + "v1-" + letters * 4


GOAL, STEP = _key("a0b1c2d3e4f50617"), _key("b1c2d3e4f5061728")
ASKED, ON_CARD = _key("c2d3e4f506172839"), _key("d3e4f5061728394a")
PRINTED, PRINTED_IN_PIECES = _key("e4f5061728394a5b"), _key("f5061728394a5b6c")
THOUGHT, THOUGHT_IN_PIECES = _key("06172839a4b5c6d7"), _key("172839a4b5c6d7e8")
TYPED = _key("2839a4b5c6d7e8f9")


def _shows_nowhere(j: Job, keys: Mapping[str, tuple[str, list[str]]]) -> None:
    """No key was sent to a window or a phone, and each stands only in the files named for it."""
    for place, (key, files) in keys.items():
        equal(leaks.shown(j, key), [], f"the messages in which the key {place} can be read")
        equal(leaks.kept(key), files, f"the files in which the key {place} can be read")


def _joined(window: Window, kind: str, field: str) -> str:
    """The pieces of a stream as they stand on the screen."""
    return "".join(m[field] for m in window.all(kind))


@job("A key shows on no card, in no output, thought, question or step, on no screen and no phone.")
async def key_beside_the_answer(j: Job) -> None:
    half = len(PRINTED_IN_PIECES) // 2
    first, second = PRINTED_IN_PIECES[:half], PRINTED_IN_PIECES[half:]
    # The second half is written when the first has long been read.
    j.put(
        "show.sh", f"echo 'One: {PRINTED}.'\nprintf 'Two: {first}'\nsleep 0.5\necho '{second}.'\n"
    )
    command = f"sh show.sh; echo 'Authorization: Bearer {ON_CARD}' > header.txt"
    pieces = [THOUGHT_IN_PIECES[i : i + 9] for i in range(0, len(THOUGHT_IN_PIECES), 9)]
    step, check = f"Try {STEP}", "test -s header.txt"
    question = {"question": f"Is it {ASKED}?", "options": [{"label": "yes"}, {"label": "no"}]}
    j.model.will(
        todo((step, "in_progress"), goal=f"The door opens with {GOAL}"),
        call("ask_user", questions=[question]),
        together(
            say(think(f"One is {THOUGHT}. "), think("Two is "), *map(think, pieces), think(".")),
            call("shell", command=command),
        ),
        call("shell", command=check, asked=f"Two: {PRINTED_IN_PIECES}."),
        *ending(step, check, "It opens."),
    )
    window = await j.open_chat()
    phone = await j.phone(window)
    await phone.show(window.chat)
    await window.write("Open the door.")
    asked = await window.choose("yes")
    card = await window.approve()
    end = await window.end(approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    await phone.end()
    equal(asked["questions"][0]["question"], f"Is it {GONE}?", "the question")
    hidden = f"sh show.sh; echo 'Authorization: Bearer {GONE}' > header.txt"
    equal(card["arguments"]["command"], hidden, "the command on the card")
    for each in (window, phone):
        thoughts = [m for m in each.all("assistant_reasoning") if not m.get("for_app")]
        thought = "".join(m["delta"] for m in thoughts)
        equal(thought, f"One is {GONE}. Two is {GONE}.", "the thoughts")
        output = _joined(each, "shell_output", "chunk")
        equal(output, f"One: {GONE}.\nTwo: {GONE}.\n", "what the command says")
        (row,) = each.all("task_list")[-1]["items"]
        equal(row["content"], f"Try {GONE}", "the step")
    holds(j.model.calls[-1].text, PRINTED, "what the model was told")
    await j.engine.end()
    # What the model is told and has said stands in one file, as it was. The others are the job's.
    memory = "conversation.json"
    _shows_nowhere(
        j,
        {
            "in the goal": (GOAL, [memory]),
            "in a step": (STEP, [memory]),
            "in the question": (ASKED, [memory]),
            "on the card": (ON_CARD, [memory, "header.txt"]),
            "in the command's output": (PRINTED, [memory, "show.sh"]),
            "in the output in pieces": (PRINTED_IN_PIECES, [memory]),
            "in a thought": (THOUGHT, []),
            "in thoughts in pieces": (THOUGHT_IN_PIECES, []),
        },
    )


@job("A text that ends like the beginning of a key is there to its last letter.")
async def begun_key_at_the_end(j: Job) -> None:
    begun = "sk-or-" + "v1"
    j.model.will(
        together(
            say(think("They begin with "), think(begun)),
            call("shell", command=f"printf 'Each one begins with '; sleep 0.3; printf {begun}"),
        ),
        say("All of them begin with ", begun, asked=begun),
        # In one piece: when the window has the first words, the engine has the last one, too.
        say(f"Or do they? See {begun}", wait("stop"), "never said"),
    )
    window = await j.open_chat()
    phone = await j.phone(window)
    await phone.show(window.chat)
    await window.write("How do keys begin?")
    await window.end(approving=True)
    await phone.end()
    late = await j.window()
    await late.show(window.chat)
    for each in (window, phone, late):
        equal(_joined(each, "assistant_reasoning", "delta"), f"They begin with {begun}", "thoughts")
        output = _joined(each, "shell_output", "chunk")
        equal(output, f"Each one begins with {begun}", "what the command says")
        equal(each.answer(), f"All of them begin with {begun}", "the answer")
    # Stopped there: what was held back until more came is shown now.
    await window.write("Really?")
    await window.sees("See ")
    await window.stop()
    await window.end()
    equal(window.answer(), f"Or do they? See {begun}", "the answer that was stopped")


@job("A key that stands in the settings shows in no message, however long: the editor hides it.")
async def key_in_the_settings_editor(j: Job) -> None:
    window = await j.window()
    await window.add_model(KEY)
    server = {"id": "notes", "transport": "stdio", "enabled": False}
    await window.ask(
        "set_mcp_server", "setup_state", command=["notes-server", "--key", TYPED], **server
    )
    editor = await window.ask("get_config_editor", "config_editor")
    shown = editor["values"]["mcp"]["servers"]["notes"]["command"]
    equal(shown, ["notes-server", "--key", GONE], "the server in the settings editor")
    # A phone is sent the settings, too, but not the editor's.
    await j.phone(window)
    await j.engine.end()
    files = ["config.yaml", "config.yaml.last-good"]
    _shows_nowhere(j, {"in the settings": (TYPED, files)})
