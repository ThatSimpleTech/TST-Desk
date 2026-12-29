"""The person takes something back: a message that was wrong, or what was done to the files."""

import os
import shutil
import stat
from pathlib import Path
from typing import Any

from wholejobs import WOKEN, Job, Window, call, ending, equal, holds, job, lacks, say, todo, true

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
    told = {file["path"]: (file["change"], file["by"]) for file in plan["files"]}
    agents = {"notes.txt": ("modify", "this"), "new.txt": ("delete", "this")}
    equal(told, {**agents, mine.name: ("delete", "hand")}, "what is new since the message, by whom")
    ticks = [file["path"] for file in plan["files"] if file["hand_edited"]]
    equal(ticks, [mine.name], "what the undo leaves alone unless the person ticks it")
    done = await window.ask("restore_files", "files_restored", plan_id=plan["plan_id"], **turn)
    equal((done["restored"], done["removed"]), (["notes.txt"], ["new.txt"]), "what it did")
    equal(done["left_alone"], [mine.name], "what it left alone")
    equal(j.files(), {"notes.txt": b"hello\n", mine.name: b"mine\n"}, "the files after the undo")


# -- a long chat of many commands ----------------------------------------------------------

#: What the agent runs after each message; everything a person's own commands do to files.
ROUNDS: tuple[tuple[str, ...], ...] = (
    (
        "printf 'two\\n' >> notes.txt",
        "sed 's/hello/good evening/' notes.txt > swap && mv swap notes.txt",
        "mv docs/guide.md docs/handbook.md",
        "mkdir -p out/deep && cp docs/handbook.md out/deep/copy.md",
        "chmod 700 run.sh && chmod 600 notes.txt",
        "rm data.bin",
        "ln -s notes.txt latest",
        "rm -r empty",
    ),
    (
        "rm -r docs",
        "printf x > 'a name with blanks.txt'",
        "for i in 1 2 3 4 5 6 7 8 9; do echo $i > out/$i.txt; done",
        "cat out/*.txt > all.txt",
        ": > run.sh",
        "mv out results",
        "echo SECRET=2 > .env",
        "rm results/1.txt && mkdir results/1.txt",
    ),
    (
        "cp -R results more && rm -r results",
        "rm latest && mkdir latest && echo a > latest/a",
        "printf 'three\\n' | cat - notes.txt > swap && mv swap notes.txt",
        "find more -name '*.txt' -type f -exec chmod 600 {} +",
        "rm -f all.txt .env",
        "echo one > data.bin",
        "mv data.bin more/ && mv more/data.bin .",
        "rm -r more latest",
    ),
)
#: The same where git is, in the last of them.
WITH_GIT = (
    "git checkout -q -b tidy && git add -A && git commit -qm 'Tidy up'",
    "git tag done && git rm -q -r results",
    "git commit -qm 'Drop the results' && git branch -q -D main",
    "echo later > later.txt && git add later.txt",
    "rm -f all.txt .env",
)
LAST = "rm -rf notes.txt run.sh src"
STILL = "test -s notes.txt"
GONE = "test ! -e src"
TIDY = "Tidy up the project"


def _everything(top: Path) -> dict[str, tuple[int, bytes]]:
    """Each file, folder and link of the project with its rights and content.

    Not ``.tst``, the engine's own.
    """
    found: dict[str, tuple[int, bytes]] = {}
    for here, folders, names in os.walk(top):
        if Path(here) == top and ".tst" in folders:
            folders.remove(".tst")
        for name in [*folders, *names]:
            path = Path(here) / name
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                content = os.fsencode(os.readlink(path))
            else:
                content = path.read_bytes() if stat.S_ISREG(mode) else b""
            found[path.relative_to(top).as_posix()] = (mode, content)
    return found


def _same(got: dict[str, tuple[int, bytes]], want: dict[str, tuple[int, bytes]], what: str) -> None:
    """Byte for byte, and only what differs is told.

    An object that git has more than before is nothing that a person or git sees: git clears
    it away itself. One that is missing or not the same counts.
    """
    odd = {name for name in got.keys() | want.keys() if got.get(name) != want.get(name)}
    more = {name for name in got.keys() - want.keys() if name.startswith(".git/objects/")}
    equal(sorted(odd - more), [], what)


async def _put_back(window: Window, **which: object) -> dict[str, Any]:
    """The person looks at what would change, ticks git where it is offered, and restores."""
    here = {"session_id": window.chat, **which}
    plan = await window.ask("preview_restore_files", "files_restore_preview", **here)
    equal(plan["covers"], "project", "what the undo knows")
    unsure = [file["path"] for file in plan["files"] if file["hand_edited"]]
    equal(unsure, [], "the files that the undo leaves to the person")
    others = [state for state in plan["git_state"] if state["by"] != "this"]
    equal(others, [], "the repositories that somebody else may have changed")
    git = [state["folder"] for state in plan["git_state"]]
    done = await window.ask(
        "restore_files", "files_restored", plan_id=plan["plan_id"], git_state=git, **here
    )
    equal((done["not_done"], done["git_state"]), ([], git), "what could not be put back")
    return done


async def _many_commands(j: Job, *, git: bool) -> None:
    window = await j.open_chat()
    # Put there only now, and taken away at the end: a repository holds times, and so
    # it would differ in the recording of each run.
    j.put("notes.txt", "hello\n")
    j.put("run.sh", "#!/bin/sh\necho hi\n").chmod(0o755)
    j.put("docs/guide.md", "# Guide\n")
    j.put("src/deep/main.py", "print('one')\n")
    j.put("data.bin", bytes(range(256)) * 40)
    j.put(".env", "SECRET=1\n")
    (j.work / "empty").mkdir()
    if git:
        j.git("init", "-q")
        j.git("config", "user.name", "Person")
        j.git("config", "user.email", "person@example.com")
        j.git("add", "notes.txt", "run.sh", "docs", "src")
        j.git("commit", "-qm", "first")
        j.put("notes.txt", "hello\nnot committed\n")
    states = [_everything(j.work)]
    rounds = (*ROUNDS[:2], (*WITH_GIT, LAST) if git else (*ROUNDS[2], LAST))
    for n, commands in enumerate(rounds):
        check = GONE if n == len(rounds) - 1 else STILL
        if n == len(rounds) - 1:  # what is kept outlives the engine
            await j.engine.end()
            await j.start()
            await window.come_back()
        j.model.will(
            todo((TIDY, "in_progress"), goal="A tidy project"),
            *(call("shell", command=command) for command in commands),
            call("shell", command=check),
            *ending(TIDY, check, "It is tidy."),
        )
        end = await window.say(f"Tidy up, part {n + 1}.", approving=True)
        equal(end["outcome"], "checked", f"how turn {n + 1} ended")
        states.append(_everything(j.work))
    ran = [m for m in window.all("tool_result") if "exit code: 0" in str(m.get("output"))]
    true(len(ran) >= sum(map(len, rounds)), f"only {len(ran)} commands went well")

    rights = stat.S_IMODE((j.data / "undo").stat().st_mode)
    equal(oct(rights), "0o700", "who may look into what is kept")

    turns = [turn["turn_id"] for turn in window.all("user_turn")]
    done = await _put_back(window, turn_id=turns[0])
    _same(_everything(j.work), states[0], "the project after the undo of all of it")
    back = await _put_back(window, turn_id=turns[0], undoes=done["seq"])
    _same(_everything(j.work), states[-1], "the project after the undo of the undo")
    await _put_back(window, turn_id=turns[0], undoes=back["seq"])
    _same(_everything(j.work), states[0], "the project after the third")
    await _put_back(window, turn_id=turns[0], undoes=back["seq"] + 1)
    await _put_back(window, turn_id=turns[1])
    _same(_everything(j.work), states[1], "the project as at the second message")
    if git:
        j.git("fsck", "--strict", "--no-dangling")
        shutil.move(j.work / ".git", j.home / "taken.git")


@job(
    "A long chat of many commands is put back byte for byte, and so is the undo, without git.",
    may_swap=WOKEN,
    long=True,
)
async def commands_are_put_back(j: Job) -> None:
    await _many_commands(j, git=False)


@job(
    "A long chat of many commands is put back byte for byte, with git's own state.",
    may_swap=WOKEN,
    long=True,
)
async def commands_are_put_back_with_git(j: Job) -> None:
    await _many_commands(j, git=True)
