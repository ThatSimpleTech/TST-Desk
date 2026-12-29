"""The engine that goes on without its app, the end of all work, and an update that waits."""

import asyncio
import sys
import time

from wholejobs import (
    WOKEN,
    Answer,
    Job,
    Window,
    call,
    ending,
    equal,
    holds,
    job,
    say,
    todo,
    true,
)
from wholejobs.box import CORE
from wholejobs.jobs.taking_back import _put_back

#: A check that goes on until the person says so. Each run of it leaves a line.
CHECK = """echo $1 >> ~/ran.log
until [ -e ~/go$1 ]; do sleep 0.02; done
test -s $1.txt
"""


def _ran(j: Job) -> list[str]:
    """The numbers of the checks that ran."""
    log = j.home / "ran.log"
    return log.read_text().split() if log.exists() else []


def _step(number: int, *, cut: bool = False) -> tuple[Answer, ...]:
    """Write a file, and check it with a command that goes on until the person says so.

    With *cut* the engine is killed in the middle of the command, and the agent runs it again.
    """
    name, step = f"{number}.txt", f"Write {number}.txt"
    check = f"sh check.sh {number}"
    again = call("shell", command=check, asked="Not finished: TST Desk restarted")
    return (
        todo((step, "in_progress"), goal=f"{name} is there", asked=f"Step {number}."),
        call("fs_write", path=name, content=f"{number}\n"),
        call("shell", command=check),
        *([again] if cut else []),
        *ending(step, check, f"Step {number} is done."),
    )


async def _runs(j: Job, window: Window, number: int) -> None:
    """Send the message and allow the step's command; until that runs."""
    await window.write(f"Step {number}.")
    await window.approve()
    async with asyncio.timeout(60):
        while True:
            if str(number) in _ran(j):
                return
            await asyncio.sleep(0.01)


def _go(j: Job, number: int) -> None:
    """The command of this step ends."""
    (j.home / f"go{number}").touch()


async def _with_an_app(j: Job) -> tuple[Window, asyncio.subprocess.Process]:
    """An open chat, with an engine that an app has started. Here the app is any program."""
    j.put("check.sh", CHECK)
    window = await j.open_chat()
    await j.engine.end()
    await window.closed()
    app = await asyncio.create_subprocess_exec("sleep", "600")
    j.engine.outlives = True
    await j.start_again(window, parent=app.pid)
    await window.show(window.chat, window.last_seq() + 1)
    return window, app


@job(
    "The app dies while the agent works: the work ends well, then the engine ends. With nothing "
    "to do it ends at once.",
    may_swap=WOKEN,
    long=True,
)
async def work_outlives_the_app(j: Job) -> None:
    j.model.will(*_step(1), say("Yes.", asked="Is it?"))
    window, app = await _with_an_app(j)
    await _runs(j, window, 1)
    app.kill()
    await app.wait()
    await asyncio.sleep(3)
    await window.leave()
    await asyncio.sleep(3)
    true(j.engine.running, "the engine ended with its app, in the middle of a command")
    j.engine.will_end()
    _go(j, 1)
    equal(await j.engine.ended(), 0, "the engine's exit code once its work was done")
    j.engine.outlives = False
    await j.start()
    await window.come_back()
    equal((await window.end())["failed"], False, "how the turn ended, with nobody there")
    holds(window.answer(), "Step 1 is done.", "the answer")
    equal(window.all("turn_resumed"), [], "the restarts in the middle of it")
    equal(_ran(j), ["1"], "how often the command ran")

    # Nothing to do: it ends at once, but not under an open window.
    await j.engine.end()
    await window.closed()
    app = await asyncio.create_subprocess_exec("sleep", "600")
    j.engine.outlives = True
    await j.start_again(window, parent=app.pid)
    await window.show(window.chat, window.last_seq() + 1)
    app.kill()
    await app.wait()
    await asyncio.sleep(3)
    await window.say("Is it?")
    equal(window.answer(), "Yes.", "an answer without the app that started the engine")
    await j.saved("Yes.")
    j.engine.will_end()
    await window.leave()
    left = time.monotonic()
    equal(await j.engine.ended(), 0, "the engine's exit code after the last window")
    j.tell(f"the engine was there for {time.monotonic() - left:.1f} s after the last window")


@job(
    "tst stop ends all work and the engine: the turn stands as stopped, no command runs on, and "
    "after the next start nothing goes on by itself.",
    may_swap=WOKEN,
    long=True,
)
async def stop_from_the_terminal(j: Job) -> None:
    j.model.will(
        *_step(1)[:3],
        say("I am here.", asked="Are you there?"),
        say("Not asked for", asked="start on it now"),  # the step that Stop left open
    )
    window, app = await _with_an_app(j)
    await _runs(j, window, 1)
    await window.write("And then tell me.")
    await window.wait("user_message_accepted")
    app.kill()
    await app.wait()
    await window.leave()
    j.engine.will_end()
    tst = f"import sys; sys.path.insert(0, {str(CORE)!r}); from tstd.cli import main; "
    words = (sys.executable, "-c", f"{tst}sys.exit(main(['stop', '--data-dir', {str(j.data)!r}]))")
    pipe = asyncio.subprocess.PIPE
    began = time.monotonic()
    stop = await asyncio.create_subprocess_exec(*words, cwd=j.home, stdout=pipe, stderr=pipe)
    out, err = await asyncio.wait_for(stop.communicate(), 60)
    j.tell(f"tst stop took {time.monotonic() - began:.1f} s")
    equal((stop.returncode, err.decode()), (0, ""), "how tst stop ended")
    holds(out.decode(), "Stopped 1 chat:", "what tst stop says")
    equal(await j.engine.ended(), 0, "the engine's exit code")

    j.engine.outlives = False
    await j.start()
    await window.come_back()
    end = await window.end()
    equal((end["error_code"], end["failed"]), ("stopped", False), "how the turn stands")
    await asyncio.sleep(3)
    equal(len(j.model.calls), 3, "how often the model was asked: nothing went on by itself")
    (held,) = window.all("queued_messages")[-1]["messages"]
    equal(held["content"], "And then tell me.", "the message that waits for Send")
    await window.say("Are you there?")
    equal(window.answer(), "I am here.", "the next answer")


#: When the engine is killed: while the update waits for the step, once it stands between two
#: steps, when it has taken a message, and so many seconds after it was told to quit.
MOMENTS: tuple[str | float, ...] = (
    "step",
    "stands",
    "taken",
    0.0,
    0.01,
    0.03,
    0.06,
    0.1,
    0.2,
    0.4,
    "ended",
)


async def _update(j: Job, window: Window, number: int, moment: str | float) -> None:
    """One step and an update, with the engine killed at *moment*; then the next start."""
    script = _step(number, cut=moment == "step")
    j.model.will(*script, say(f"And {number}.", asked=f"More {number}?"))
    earlier = len(j.model.calls)
    await _runs(j, window, number)
    await window.send("drain", between_steps=True, timeout_s=60, hold_s=60)
    if moment != "step":
        _go(j, number)
        drained = await window.wait("drain_result")
        equal((drained["running"], drained["paused"]), ([], [window.chat]), "what still runs")
    asked = moment in ("step", "stands")
    if not asked:
        await window.write(f"More {number}?")
        await window.wait("user_message_accepted")
    if moment == "ended":
        await j.engine.end()
    elif isinstance(moment, float):
        await window.send("shutdown")
        await asyncio.sleep(moment)
    if j.engine.running:
        await j.engine.kill()
    equal(len(j.model.calls), earlier + 3, "how often the model was asked before the restart")
    _go(j, number)
    await j.start()
    await window.come_back()
    if moment == "step":
        await window.approve()
    await window.sees(f"Step {number} is done.")
    if asked:
        await window.write(f"More {number}?")
    await window.sees(f"And {number}.")
    await window.end() if asked else None


@job(
    "An engine that is killed at any moment of an update loses no message, no answer and no way "
    "back, and does no step twice.",
    may_swap=WOKEN,
    long=True,
)
async def killed_during_an_update(j: Job) -> None:
    j.put("check.sh", CHECK)
    j.repository()
    window = await j.open_chat()
    before = j.files()
    for number, moment in enumerate(MOMENTS):
        await _update(j, window, number, moment)
        await j.saved(f"And {number}.")
    ran = [0, *range(len(MOMENTS))]  # the first one was cut, and the agent ran it again
    equal(_ran(j), [str(number) for number in ran], "the steps that ran")
    fresh = await j.window()
    await fresh.show(window.chat)
    said = [text for text, _ in fresh.turns()]
    for number in range(len(MOMENTS)):
        for text in (f"Step {number}.", f"More {number}?"):
            equal(sum(text in words for words in said), 1, f"how often {text!r} is in the chat")
    turns = [turn["turn_id"] for turn in window.all("user_turn")]
    await _put_back(window, turn_id=turns[0])
    equal(j.files(), before, "the files after the undo of all of it")
