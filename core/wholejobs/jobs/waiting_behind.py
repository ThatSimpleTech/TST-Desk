"""Messages wait behind the turn that a hard stop cuts: they follow it, or wait for the person."""

import asyncio
from collections.abc import Callable
from pathlib import Path

from wholejobs import KEY, WOKEN, Job, Window, call, equal, job, lacks, say, true, wait

SECOND, THIRD = "Write two.txt.", "Write three.txt."
#: The Stop ends this command at once, but not what it left behind: that holds the output open,
#: and the engine waits some seconds for it before the turn has ended.
SLOW_TO_STOP = "echo half > half.txt; setsid sleep 40 & sleep 60"


def _turns(window: Window) -> list[str]:
    """What the person wrote, as the chat shows it to this window."""
    seen = {m["seq"]: m["content"] for m in window.all("user_turn")}
    return [seen[seq] for seq in sorted(seen)]


async def _behind(window: Window, *texts: str) -> None:
    for text in texts:
        message_id = await window.write(text)
        await window.wait("user_message_accepted", message_id=message_id)


def _follow(window: Window) -> list[str]:
    """What the newest list names as sent and not begun."""
    return [message["content"] for message in window.all("queued_messages")[-1]["following"]]


async def _held(j: Job, window: Window, calls: int) -> None:
    """Both messages wait for the person's Send, and nobody asked the model for them."""
    await j.saved()
    held = window.all("queued_messages")[-1]["messages"]
    equal([message["content"] for message in held], [SECOND, THIRD], "the messages that wait")
    equal(_follow(window), [], "messages that begin by themselves")
    equal(len(j.model.calls), calls, "the model calls so far")
    lacks(j.model.calls[-1].text, SECOND, "what the model was told")


async def _quietly(window: Window) -> None:
    """Without the app's questions about the work, from the next chat on."""
    path = ["loop", "enforcement"]
    await window.ask("set_config_value", "config_editor", path=path, value="off")


async def _open(j: Job) -> Window:
    """A chat without the app's questions about the work: this is about the messages."""
    window = await j.open_chat()
    await _quietly(window)
    await window.new_chat()
    return window


async def _until(there: Callable[[], bool], seconds: float = 60) -> None:
    async with asyncio.timeout(seconds):
        while not there():  # noqa: ASYNC110 - files tell nobody
            await asyncio.sleep(0.02)


@job(
    "Three messages in a row, and the engine dies in the first: all of it is done, each once "
    "and in its order, with nobody there.",
    may_swap=WOKEN,
)
async def what_waited_follows(j: Job) -> None:
    j.model.will(
        call("fs_write", path="one.txt", content="1\n", asked="Write one.txt."),
        say("One is ", wait("never"), "there."),
        say("One is there.", asked="one.txt"),
        call("fs_write", path="two.txt", content="2\n", asked=SECOND),
        say("Two is there."),
        call("fs_write", path="three.txt", content="3\n", asked=THIRD),
        say("Three is there.", wait("the end")),
    )
    window = await _open(j)
    await window.write("Write one.txt.")
    await window.sees("One is ")
    await _behind(window, SECOND, THIRD)
    await j.saved("One is ")
    await j.engine.kill()
    await j.start()  # no window: nobody opens the app, and nobody opens the chat
    await j.model.waits("the end")
    equal([j.read(f"{name}.txt") for name in ("one", "two", "three")], ["1\n", "2\n", "3\n"], "all")
    await window.come_back()
    j.model.go_on("the end")
    await window.sees("Three is there.")
    await window.wait("turn_complete", fits=lambda m: m["seq"] > window.all("user_turn")[-1]["seq"])
    ends = {m["seq"]: m["failed"] for m in window.all("turn_complete")}
    equal(list(ends.values()), [False, False, False], "how the turns ended")
    equal(_turns(window), ["Write one.txt.", SECOND, THIRD], "what the person said")
    (told,) = {m["seq"]: m for m in window.all("queued_messages")}.values()
    equal(told["messages"], [], "messages that wait for the person")
    equal(_follow(window), [SECOND, THIRD], "messages that the window shows as sent")
    began = {m["turn_id"]: m["content"] for m in window.all("user_turn")}
    ids = [message["queued_id"] for message in told["following"]]
    equal([began[one] for one in ids], [SECOND, THIRD], "the turns that take their place")
    equal(len({m["seq"] for m in window.all("turn_resumed")}), 1, "lines that say it goes on")


@job(
    "The first message of a chat waits for the setup of the chat's own copy of the project, and "
    "the engine dies: the message begins by itself, in that copy, with nobody there.",
    may_swap=WOKEN,
)
async def what_waited_before_any_turn_begins(j: Job) -> None:
    j.put("beds.txt", "tulips\n")
    j.put(".tst/config.yaml", "worktree:\n  setup: echo begun > setup.txt; sleep 60\n")
    j.repository()
    j.model.will(
        call("fs_write", path="one.txt", content="1\n", asked="Write one.txt."),
        say("One is there.", wait("the end")),
    )
    window = await j.window()
    await window.add_model(KEY)
    await _quietly(window)
    await window.send("open_workspace", path=str(j.work), worktree=True)
    await window.show(str((await window.wait("session_state"))["session_id"]))
    copy = Path((await window.wait("worktree_state"))["worktree"]["path"])
    card = next(m for m in window.all("boundary_update") if m["config_trust"])["config_trust"]
    yes = {"session_id": window.chat, "sha256": card["sha256"], "trust": True}
    await window.ask("trust_workspace_config", "boundary_update", **yes)
    await _until((copy / "setup.txt").exists)
    await _behind(window, "Write one.txt.")
    equal((_turns(window), len(j.model.calls)), ([], 0), "what began before the engine died")
    await j.engine.kill()
    await j.start()  # no window: nobody opens the app, and nobody opens the chat
    await j.model.waits("the end")
    equal((copy / "one.txt").read_text(), "1\n", "what was written in the copy")
    await window.come_back()
    j.model.go_on("the end")
    equal((await window.end())["failed"], False, "how the turn ended")
    equal(_turns(window), ["Write one.txt."], "what the person said")
    equal(_follow(window), ["Write one.txt."], "messages that the window shows as sent")
    equal(window.all("queued_messages")[-1]["messages"], [], "messages that wait for the person")


@job(
    "Three messages, and the engine dies in the first: the window shows the other two as sent, "
    "the person takes one of them out, and only the other one is done.",
    may_swap=WOKEN,
)
async def what_waits_is_seen_and_taken_out(j: Job) -> None:
    j.model.will(
        say("One is ", wait("never"), "there."),
        say("One ", wait("the person"), "is there.", asked="Write one.txt."),
        call("fs_write", path="three.txt", content="3\n", asked=THIRD),
        say("Three is there."),
    )
    window = await _open(j)
    await window.write("Write one.txt.")
    await window.sees("One is ")
    await _behind(window, SECOND, THIRD)
    await j.saved("One is ")
    await j.engine.kill()
    await j.start_again(window)
    await window.show(window.chat)
    await window.wait("queued_messages")
    equal(_follow(window), [SECOND, THIRD], "messages that the window shows as sent")
    second, third = window.all("queued_messages")[-1]["following"]
    here = {"session_id": window.chat}
    left = await window.ask(
        "remove_queued", "queued_messages", queued_id=second["queued_id"], **here
    )
    equal([m["content"] for m in left["following"]], [THIRD], "what is left")
    j.model.go_on("the person")
    await window.sees("Three is there.")
    await window.wait("turn_complete", fits=lambda m: m["seq"] > window.all("user_turn")[-1]["seq"])
    equal(_turns(window), ["Write one.txt.", THIRD], "what the person said")
    equal(window.all("user_turn")[-1]["turn_id"], third["queued_id"], "the turn of the last one")
    lacks(" ".join(call.text for call in j.model.calls), SECOND, "what the model was told")
    true("two.txt" not in j.files(), "nobody did what was taken out")


@job(
    "What waited behind a turn that the person stopped waits for the person, when the engine "
    "dies before the turn has ended.",
    may_swap=WOKEN,
)
async def what_waited_waits_after_a_stop(j: Job) -> None:
    j.model.will(call("shell", command=SLOW_TO_STOP), say("Two.", asked=SECOND))
    window = await _open(j)
    await window.write("Write one.txt.")
    await window.approve()
    await _until(lambda: "half.txt" in j.files())
    await _behind(window, SECOND, THIRD)
    place = j.data / "sessions" / window.chat / "turn.json"
    true(place.exists(), "the engine wrote down where the turn stands")
    await window.stop()
    await _until(lambda: not place.exists(), 4)
    await j.engine.kill()
    equal(window.all("turn_complete"), [], "the turns that ended before the engine died")
    await j.start_again(window)
    await window.show(window.chat)
    await _held(j, window, 1)
    first = window.all("queued_messages")[-1]["messages"][0]["queued_id"]
    await window.send("send_queued", session_id=window.chat, queued_id=first)
    await window.sees("Two.")


@job(
    "What waited behind a turn that is paused at a limit waits for the person after a hard stop, "
    "also when the turn goes on.",
    may_swap=WOKEN,
)
async def what_waited_waits_in_a_pause(j: Job) -> None:
    j.put("a.txt", "the word is plum\n")
    j.put(".tst/config.yaml", "caps:\n  max_iterations: 1\n")
    j.model.will(call("fs_read", path="a.txt"))
    window = await _open(j)
    await window.write("Which word is in a.txt?")
    limit = (await window.wait("session_state", state="paused"))["reason"]
    await _behind(window, SECOND, THIRD)
    await j.saved()
    await j.engine.kill()
    await j.start_again(window)
    await window.show(window.chat)
    paused = await window.wait("session_state", state="paused")
    equal(paused["reason"], limit, "why it waits")
    await _held(j, window, 1)


@job(
    "What waited behind a turn that crashed twice at one step waits for the person, who lets the "
    "turn go on.",
    may_swap=WOKEN,
)
async def what_waited_waits_after_two_crashes(j: Job) -> None:
    j.model.will(
        say("One. ", wait("the first")),
        say("One and ", wait("the second"), asked="Count to two."),
        say("One, two.", asked="Count to two."),
    )
    window = await j.open_chat()
    await window.write("Count to two.")
    for told in ("One. ", "One and "):
        await window.sees(told)
        if told == "One. ":
            await _behind(window, SECOND, THIRD)
        await j.saved(told)
        await j.engine.kill()
        await j.start()
        await window.come_back()
        if told == "One. ":
            await window.wait("queued_messages")
            equal(_follow(window), [SECOND, THIRD], "messages that follow after one crash")
            equal(
                window.all("queued_messages")[-1]["messages"], [], "messages held after one crash"
            )
    await window.wait("session_state", state="paused")
    await _held(j, window, 2)
    await window.send("resume", session_id=window.chat)
    equal((await window.end())["failed"], False, "how the turn ended")
    equal(window.answer(), "One, two.", "the answer")
    await _held(j, window, 3)
