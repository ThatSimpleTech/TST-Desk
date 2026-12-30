"""What stands below the card at a job's end: the result, and which files changed (TD-5601)."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import Chat, call, listed, met, say, shell, write
from tests.shell_told import told
from tests.test_ending_table import project
from tests.test_shell_tools import _python
from tests.test_work_points import posix
from tests.undo_chat import Chat as Folder
from tests.undo_chat import attach_undo
from tstd.alert_text import message_for
from tstd.alerts import alert_for
from tstd.artifacts import ArtifactStore
from tstd.autonomy.runner import CONTINUE_PREFIX
from tstd.config import SessionConfig
from tstd.daemon import _turn_ending
from tstd.mock import Script
from tstd.protocol import (
    DaemonEvent,
    OpenResult,
    ShowTurnChanges,
    TodoLoop,
    ToolCall,
    ToolResult,
    TurnCard,
    TurnComplete,
    UserTurn,
)
from tstd.session import SessionEventLog
from tstd.session_persist import SessionPersist
from tstd.tools import write as write_tools
from tstd.turn_result import NAMED, Left, left_behind, open_result, show_changes
from tstd.undo_store import close_all

__all__ = ["project", "told"]

PAGE = "<h1>Pancakes</h1>\n"
CARDS = {"request": "Make cards.html of my recipes.", "quality": "Easy to read.", "check": "Look."}
STEPS = (("Write the cards", "done"), ("Give them colours", "done"))


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    attach_undo(chat.session, project.parent / "data")
    yield chat
    await chat.close()
    close_all(project.parent / "data")


def _left(ended: TurnComplete) -> tuple[list[str], list[tuple[str, str]], int | None]:
    return ended.result, [(file.path, file.change) for file in ended.changed], ended.changed_count


# ── At the end of a job ──────────────────────────────────────────────────


@posix
async def test_the_end_names_the_result_and_counts_what_commands_did(chat: Chat) -> None:
    (chat.root / "old.txt").write_text("old")
    line = _python("open('style.css', 'w').write('h1 {}'); import os; os.remove('old.txt')")
    build = [write(PAGE, "cards.html"), write("Pancakes", "notes.md"), shell(line)]
    ended = await chat.send("Make cards.", *build, listed(*STEPS, goal=CARDS), *met("Done.", 6))
    assert ended.card is not None
    changed = [
        ("cards.html", "added"),
        ("notes.md", "added"),
        ("old.txt", "removed"),
        ("style.css", "added"),
    ]
    assert _left(ended) == (["cards.html"], changed, 4)
    asked = next(e for e in chat.session.event_log.all_events if isinstance(e, UserTurn))
    assert ended.turn_id == asked.turn_id
    assert ended.undo_point is not None


@posix
async def test_an_answer_has_nothing_below_it(chat: Chat) -> None:
    ended = await chat.send("What is two and two?", say("Four."))
    assert _left(ended) == ([], [], None)
    ended = await chat.send("Is the page there?", shell("ls"), say("No."), *met("No.", 4))
    assert (ended.result, ended.changed) == ([], [])


@posix
async def test_without_an_undo_the_file_tools_say_it(project: Path) -> None:
    chat = Chat(project)
    build = [write(PAGE, "cards.html"), listed(*STEPS, goal=CARDS)]
    ended = await chat.send("Make cards.", *build, *met("Done.", 6))
    await chat.close()
    assert _left(ended) == (["cards.html"], [], None)
    assert ended.undo_point is None


@posix
async def test_go_on_still_shows_what_the_job_made_before(chat: Chat) -> None:
    more = listed(*STEPS, ("Add a photo", "blocked", "No photo yet"), goal=CARDS)
    first = await chat.send("Make cards.", write(PAGE, "cards.html"), more, *met("Done.", 6))
    assert first.result == ["cards.html"]
    done = call("task_list", tasks=[{"n": 3, "status": "done"}])
    ended = await chat.send("continue", shell("true"), done, *met("Checked.", 6))
    assert _left(ended) == (["cards.html"], [], 0)
    # Another job is about its own files alone.
    goal = {**CARDS, "request": "Write a letter to the bank."}
    build = [write("Dear bank", "letter.md"), listed(("Write the letter", "done"), goal=goal)]
    ended = await chat.send("Write a letter to the bank.", *build, *met("Done.", 6))
    assert _left(ended) == (["letter.md"], [("letter.md", "added")], 1)


@posix
async def test_what_git_ignores_is_not_counted(chat: Chat) -> None:
    line = (
        "git init -q . && printf 'out/\\nlogs/\\n' > .gitignore && mkdir -p out logs"
        " && echo x > logs/a.log && echo cards > out/cards.html"
    )
    ended = await chat.send(
        "Make cards.", shell(line), listed(*STEPS, goal=CARDS), *met("Done.", 6)
    )
    # The result counts, though git is told to ignore it.
    changed = [(".gitignore", "added"), ("out/cards.html", "added")]
    assert _left(ended) == (["out/cards.html"], changed, 2)


@posix
async def test_the_card_shows_the_file_that_the_reply_names(chat: Chat) -> None:
    build = [write(PAGE, "cards.html"), write("My notes", "notes.md")]
    goal = {**CARDS, "request": "Make cards of my recipes."}
    build += [listed(*STEPS, goal=goal), *met("The cards are in cards.html.", 6)]
    ended = await chat.send("Make cards.", *build)
    assert ended.result == ["cards.html"]  # and not notes.md, which changed last


# ── A turn that the app began goes on with the job (TD-5602) ─────────────

ENDED = "npm run build has ended."
BUILD = ("Look at the build", "blocked", "It is not built yet")


async def _waits(chat: Chat) -> TurnComplete:
    """The end of a job that made a page and waits for a command."""
    goal = {**CARDS, "request": "Make cards of my recipes."}
    build = [
        write(PAGE, "cards.html"),
        write("My notes", "notes.md"),
        listed(*STEPS, BUILD, goal=goal),
    ]
    return await chat.send("Make cards.", *build, *met("The cards are in cards.html.", 6))


async def _list(chat: Chat, ended: TurnComplete) -> list[str]:
    """The files behind the number of that ending."""
    assert ended.turn_id is not None
    msg = ShowTurnChanges(session_id=chat.session.id, turn_id=ended.turn_id)
    shown = json.loads(await show_changes(chat.session, msg))
    assert shown["type"] == "turn_changes", shown
    return [file["path"] for file in shown["files"]]


@posix
async def test_the_end_after_the_app_woke_the_agent_shows_the_whole_job(chat: Chat) -> None:
    first = await _waits(chat)
    made = [("cards.html", "added"), ("notes.md", "added")]
    assert _left(first) == (["cards.html"], made, 2)

    done = call("task_list", tasks=[{"n": 3, "status": "done"}])
    build = [write("h1 {}", "style.css"), done, *met("It is built.", 6)]
    ended = await chat.send(ENDED, *build, from_app=True)
    assert _left(ended) == (["cards.html"], [*made, ("style.css", "added")], 3)
    # Each ending has the files of its own number behind it.
    assert await _list(chat, first) == ["cards.html", "notes.md"]
    assert await _list(chat, ended) == ["cards.html", "notes.md", "style.css"]


@posix
async def test_it_shows_them_also_when_the_agent_only_answers(chat: Chat) -> None:
    await _waits(chat)
    ended = await chat.send(ENDED, *met("It is built.", 6), from_app=True)
    assert (ended.result, ended.changed_count) == (["cards.html"], 2)
    # What the person writes is a message of its own.
    ended = await chat.send("Thanks! What is two and two?", *met("Four.", 6))
    assert _left(ended) == ([], [], None)


@posix
async def test_a_first_version_after_the_app_woke_the_agent_counts_from_the_persons_message(
    chat: Chat,
) -> None:
    """The first round begins in the app's turn, and names what the person's turn made. No
    later turn of the app's names it again."""
    await _waits(chat)
    done = call("task_list", tasks=[{"n": 3, "status": "done"}])
    await chat.send(ENDED, shell("true"), done, *met("It is built.", 6), from_app=True)
    events = chat.session.event_log.all_events
    assert [e.result for e in events if _is_first_version(e)] == [["cards.html"]]
    more = [write(MORE, "cards.html"), shell("true")]
    await chat.send("npm test has ended.", *more, *met("The tests pass.", 6), from_app=True)
    events = chat.session.event_log.all_events
    assert [e.result for e in events if _is_first_version(e)] == [["cards.html"]]


@posix
async def test_the_next_step_of_an_unattended_run_goes_on_with_the_job(chat: Chat) -> None:
    """Who comes back in the morning reads the last card. The app wrote that step's message."""
    await _waits(chat)
    done = call("task_list", tasks=[{"n": 3, "status": "done"}])
    step = f"{CONTINUE_PREFIX} Objective: cards of my recipes. Finished 1 turn."
    ended = await chat.send(step, shell("true"), done, *met("It is built.", 6))
    made = [("cards.html", "added"), ("notes.md", "added")]
    assert _left(ended) == (["cards.html"], made, 2)


def _is_first_version(event: DaemonEvent) -> bool:
    return isinstance(event, TodoLoop) and bool(event.result)


async def _stops(chat: Chat, once: Callable[[DaemonEvent], bool], **how: Any) -> None:
    """The person presses Stop once the log has such an event."""
    async with asyncio.timeout(30):
        while not any(map(once, chat.session.event_log.all_events)):  # noqa: ASYNC110
            await asyncio.sleep(0.01)
    await chat.session.stop_turn(**how)


@posix
async def test_good_enough_ends_the_turn_with_its_result(chat: Chat) -> None:
    pressing = asyncio.create_task(_stops(chat, _is_first_version, good_enough=True))
    build = [write(PAGE, "cards.html"), listed(*STEPS, goal=CARDS), say("Done.")]
    looks = [shell(f"sleep 0.2; echo {n}") for n in range(40)]
    ended = await chat.send("Make cards.", *build, *looks)
    await pressing
    assert (ended.error_code, ended.card) == ("stopped", TurnCard(state="unchecked"))
    assert _left(ended) == (["cards.html"], [("cards.html", "added")], 1)
    # Who pressed it needs no notice of it, and the list of chats says what the card says.
    assert alert_for(ended) is None
    assert _turn_ending(ended) is None
    assert not chat.session.good_enough


def _after_the_first(chat: Chat, count: int = 1) -> bool:
    """*count* calls have come back since the first version was shown."""
    events = chat.session.event_log.all_events
    first = next((n for n, event in enumerate(events) if _is_first_version(event)), len(events))
    return sum(isinstance(event, ToolResult) for event in events[first:]) >= count


async def _good_enough(chat: Chat, *then: Script, before: Sequence[Script] = ()) -> TurnComplete:
    """The end of a job whose first version is cards.html and old.txt. *then* was done before
    the person pressed "Good enough"."""
    (chat.root / "old.txt").write_text("old")
    build = [write(PAGE, "cards.html"), *before, listed(*STEPS, goal=CARDS), say("Done.")]
    looks = [shell(f"sleep 0.2; echo {n}") for n in range(40)]
    done = max(len(then), 1)
    pressing = asyncio.create_task(
        _stops(chat, lambda _: _after_the_first(chat, done), good_enough=True)
    )
    ended = await chat.send("Make cards.", *build, *then, *looks)
    await pressing
    assert ended.card is not None
    assert (ended.error_code, ended.card.state) == ("stopped", "unchecked")
    return ended


def _line(ended: TurnComplete) -> str | None:
    assert ended.card is not None
    return ended.card.line


MORE = "<h1>Pancakes and waffles</h1>\n"


@posix
@pytest.mark.parametrize(
    ("then", "line"),
    [
        ([shell("cat cards.html")], None),
        ([write(MORE, "cards.html")], "cards.html was changed after the first version."),
        ([write("h1 {}", "style.css")], "style.css was added after the first version."),
        ([shell("rm old.txt")], "old.txt was deleted after the first version."),
        (
            [write(MORE, "cards.html"), shell("rm old.txt; echo 'h1 {}' > style.css")],
            "3 files were changed after the first version.",
        ),
        # Changed and changed back: it is the first version again.
        ([write(MORE, "cards.html"), write(PAGE, "cards.html")], None),
    ],
)
async def test_good_enough_says_what_changed_after_the_first_version(
    chat: Chat, then: list[Script], line: str | None
) -> None:
    assert _line(await _good_enough(chat, *then)) == line


@posix
async def test_what_the_person_changed_after_the_first_version_is_not_named(chat: Chat) -> None:
    async def by_hand(event: DaemonEvent, _: SessionEventLog) -> None:
        if _is_first_version(event):
            (chat.root / "old.txt").write_text("mine")

    chat.session.event_log.subscribe(by_hand)
    ended = await _good_enough(chat, write(MORE, "cards.html"))
    assert (chat.root / "old.txt").read_text() == "mine"
    assert _line(ended) == "cards.html was changed after the first version."


@posix
async def test_what_git_ignores_is_not_named_either(chat: Chat) -> None:
    line = "git init -q . && echo 'logs/' > .gitignore && mkdir logs"
    ended = await _good_enough(chat, shell("echo x > logs/a.log"), before=[shell(line)])
    assert _line(ended) is None


@posix
async def test_a_write_under_way_is_waited_for_and_named(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    begun = asyncio.Event()
    writes = write_tools._atomic_write

    def slowly(target: Path, content: str) -> None:
        if content == MORE:
            loop.call_soon_threadsafe(begun.set)
            time.sleep(0.5)
        writes(target, content)

    async def presses() -> None:
        await begun.wait()
        assert (chat.root / "cards.html").read_text() == PAGE
        await chat.session.stop_turn(good_enough=True)

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(write_tools, "_atomic_write", slowly)
    pressing = asyncio.create_task(presses())
    build = [write(PAGE, "cards.html"), listed(*STEPS, goal=CARDS), say("Done.")]
    ended = await chat.send("Make cards.", *build, write(MORE, "cards.html"), *met("Done.", 6))
    await pressing
    assert (chat.root / "cards.html").read_text() == MORE
    assert _line(ended) == "cards.html was changed after the first version."


@posix
async def test_without_an_undo_the_file_tools_name_what_changed_later(project: Path) -> None:
    chat = Chat(project)
    ended = await _good_enough(chat, write(MORE, "cards.html"))
    await chat.close()
    assert _line(ended) == "cards.html was changed after the first version."


@posix
async def test_good_enough_ends_also_when_the_undo_fails(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fails(*_: Any) -> None:
        raise OSError("disk")

    monkeypatch.setattr("tstd.turn_result._later", fails)
    ended = await _good_enough(chat, write(MORE, "cards.html"))
    assert (_line(ended), ended.result) == (None, ["cards.html"])


@posix
async def test_a_plain_stop_has_no_card_and_no_result(chat: Chat) -> None:
    pressing = asyncio.create_task(_stops(chat, lambda event: isinstance(event, ToolCall)))
    looks = [shell(f"sleep 0.2; echo {n}") for n in range(40)]
    ended = await chat.send("Make cards.", write(PAGE, "cards.html"), *looks)
    await pressing
    assert (ended.error_code, ended.card, _left(ended)) == ("stopped", None, ([], [], None))
    assert _turn_ending(ended) == "stopped"


async def test_a_turn_ends_also_when_the_undo_fails(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fails(*_: Any) -> None:
        raise OSError("disk")

    monkeypatch.setattr("tstd.turn_result._changes", fails)
    ended = await chat.send("Make cards.", write(PAGE, "cards.html"), *met("Done.", 6))
    assert ended.card is not None
    assert _left(ended) == ([], [], None)


# ── "4 files changed" ────────────────────────────────────────────────────


@pytest.fixture
async def folder(tmp_path: Path) -> AsyncIterator[Folder]:
    top = tmp_path / "work"
    top.mkdir()
    yield Folder(top, tmp_path / "data")
    close_all(tmp_path / "data")


async def _asked(folder: Folder, text: str = "Make cards.") -> int:
    seq = await folder.says(text)
    called = ToolCall(
        session_id=folder.session.id, tool_call_id="c", name="shell", arguments={}, seq=1
    )
    await folder.session.event_log.add(called)
    return seq


async def _ends(folder: Folder) -> Left:
    left = await left_behind(folder.session)
    ended = TurnComplete(
        session_id=folder.session.id,
        tokens=1,
        cost=0,
        tier="brain",
        duration=1,
        card=TurnCard(state="done"),
        **left.fields(),
        seq=1,
    )
    await folder.session.event_log.add(ended)
    return left


async def _shown(folder: Folder, turn: str = "Make cards.") -> dict[str, Any]:
    msg = ShowTurnChanges(session_id=folder.session.id, turn_id=turn)
    reply: dict[str, Any] = json.loads(await show_changes(folder.session, msg))
    return reply


def _rows(shown: dict[str, Any]) -> dict[str, tuple[str, str, str | None]]:
    return {row["path"]: (row["change"], row["by"], row["unseen"]) for row in shown["files"]}


@posix
async def test_the_list_has_each_file_before_and_after(folder: Folder) -> None:
    (folder.top / "notes.md").write_text("one\ntwo\n")
    (folder.top / ".env").write_text("PORT=1\n")
    await _asked(folder)
    await folder.shell("printf 'one\\nthree\\n' > notes.md; echo PORT=2 > .env")
    await folder.shell(
        "printf '\\211PNG\\0\\1' > photo.png; head -c 300000 /dev/zero | tr '\\0' a > a.txt"
    )
    left = await _ends(folder)
    assert (left.changed_count, left.result) == (4, ["a.txt"])
    shown = await _shown(folder)
    assert _rows(shown) == {
        ".env": ("changed", "this", "keys"),
        "a.txt": ("added", "this", "big"),
        "notes.md": ("changed", "this", None),
        "photo.png": ("added", "this", "text"),
    }
    assert "-two" in shown["diff"]
    assert "+three" in shown["diff"]
    assert "PORT" not in shown["diff"]
    # What happens later is another turn's.
    await _asked(folder, "Again.")
    await folder.shell("echo later > notes.md; echo x > later.md")
    assert await _shown(folder) == shown


@posix
async def test_what_somebody_else_changed_is_named_and_not_counted(folder: Folder) -> None:
    (folder.top / "mine.md").write_text("mine\n")
    await _asked(folder)
    await folder.calls("fs_write", path="cards.html", content=PAGE)
    (folder.top / "mine.md").write_text("mine, by hand\n")
    left = await _ends(folder)
    assert [(file.path, file.change) for file in left.changed] == [("cards.html", "added")]
    assert left.changed_count == 1
    shown = await _shown(folder)
    assert _rows(shown) == {
        "cards.html": ("added", "this", None),
        "mine.md": ("changed", "hand", None),
    }
    assert "by hand" not in shown["diff"]


@posix
async def test_the_ending_names_fifty_and_the_list_has_all(folder: Folder) -> None:
    await _asked(folder)
    await folder.shell(f"for n in $(seq 100 {100 + NAMED}); do echo $n > card-$n.txt; done")
    left = await _ends(folder)
    assert (len(left.changed), left.changed_count) == (NAMED, NAMED + 1)
    assert len((await _shown(folder))["files"]) == NAMED + 1


@posix
async def test_a_key_in_a_file_is_not_shown(folder: Folder) -> None:
    await _asked(folder)
    key = "sk-ant-api03-" + "a1B2c3D4" * 8
    await folder.calls("fs_write", path="notes.md", content=f"The key is {key}\n")
    await _ends(folder)
    shown = await _shown(folder)
    assert "The key is" in shown["diff"]
    assert key not in shown["diff"]


@posix
async def test_when_the_copies_are_gone_it_says_so(folder: Folder) -> None:
    await _asked(folder)
    await folder.calls("fs_write", path="cards.html", content=PAGE)
    await _ends(folder)
    assert (await _shown(folder, "Never asked."))["code"] == "turn_not_found"
    folder.session.undo = None
    gone = await _shown(folder)
    assert (gone["code"], gone["in_reply_to"]) == ("restore_gone", "show_turn_changes")
    assert gone["message"] == "TST Desk no longer has a copy of how these files were before."


# ── Open ─────────────────────────────────────────────────────────────────


@pytest.fixture
def store(tmp_path: Path) -> ArtifactStore:
    return ArtifactStore(SessionPersist(tmp_path / "sessions"))


async def _names(folder: Folder, *paths: str) -> None:
    ended = TurnComplete(
        session_id=folder.session.id,
        tokens=1,
        cost=0,
        tier="brain",
        duration=1,
        result=list(paths),
        seq=1,
    )
    await folder.session.event_log.add(ended)


async def _opens(
    folder: Folder, store: ArtifactStore, path: str, *, send: bool = True, most: int = 1_000
) -> dict[str, Any]:
    msg = OpenResult(session_id=folder.session.id, path=path, send=send)
    config = SessionConfig(send_file_max_bytes=most)
    reply: dict[str, Any] = json.loads(await open_result(folder.session, msg, store, config))
    return reply


async def test_only_what_an_ending_named_opens(folder: Folder, store: ArtifactStore) -> None:
    (folder.top / "secret.md").write_text("mine")
    (folder.top / "cards.html").write_text(PAGE)
    await _names(folder, "cards.html")
    for path in ("secret.md", "../secret.md", "./cards.html", "/etc/hostname"):
        for send in (True, False):
            refused = await _opens(folder, store, path, send=send)
            assert (refused["code"], refused["in_reply_to"]) == ("not_a_result", "open_result")
    here = await _opens(folder, store, "cards.html", send=False)
    assert (here["type"], here["full_path"]) == ("result_file", str(folder.top / "cards.html"))
    assert here["file"] is None


async def test_a_first_version_opens_too(folder: Folder, store: ArtifactStore) -> None:
    (folder.top / "cards.html").write_text(PAGE)
    first = TodoLoop(
        session_id=folder.session.id,
        kind="review_started",
        round=1,
        result=["cards.html"],
        seq=1,
    )
    await folder.session.event_log.add(first)
    assert (await _opens(folder, store, "cards.html"))["file"]["name"] == "cards.html"


async def test_a_window_elsewhere_gets_a_copy_and_the_same_one_again(
    folder: Folder, store: ArtifactStore
) -> None:
    (folder.top / "cards.html").write_text(PAGE)
    await _names(folder, "cards.html")
    first = await _opens(folder, store, "cards.html")
    assert (first["full_path"], first["path"], first["whole"]) == (None, "cards.html", True)
    assert first["file"]["size"] == len(PAGE)
    assert await _opens(folder, store, "cards.html") == first
    (folder.top / "cards.html").write_text(PAGE + PAGE)
    later = await _opens(folder, store, "cards.html")
    assert later["file"]["artifact_id"] != first["file"]["artifact_id"]


@pytest.mark.parametrize(
    ("page", "whole"),
    [
        ('<link rel="stylesheet" href="style.css">', False),
        ("<img src=photos/cake.jpg>", False),
        ('<script src="./app.js"></script>', False),
        ('<a href="#top">Up</a><img src="data:image/png;base64,AAAA">', True),
        ('<a href="https://example.com">Out</a><script src="//example.com/a.js"></script>', True),
        ('<a href="mailto:me@example.com">Write</a>', True),
    ],
)
async def test_a_page_with_files_beside_it_is_not_whole(
    folder: Folder, store: ArtifactStore, page: str, whole: bool
) -> None:
    (folder.top / "index.html").write_text(page)
    await _names(folder, "index.html")
    assert (await _opens(folder, store, "index.html"))["whole"] is whole


@posix
async def test_what_does_not_open_says_why(folder: Folder, store: ArtifactStore) -> None:
    outside = folder.top.parent / "outside.md"
    outside.write_text("x")
    (folder.top / "big.pdf").write_bytes(b"x" * 2_000)
    (folder.top / "folder").mkdir()
    odd = "a\u202efdp.exe\n.md"
    await _names(folder, "gone.pdf", "big.pdf", "folder")
    await _names(folder, str(outside), odd)

    async def why(path: str, **more: Any) -> tuple[str, str]:
        reply = await _opens(folder, store, path, **more)
        assert reply["files"] == [path]
        return reply["code"], reply["message"]

    gone = ("file_missing", "gone.pdf is not there any more.")
    assert await why("gone.pdf") == await why("gone.pdf", send=False) == gone
    big = (
        "big.pdf is too big to send here (2.0 KB, and the most is 1.0 KB). Open it on the computer."
    )
    assert await why("big.pdf") == ("file_too_large", big)
    assert (await _opens(folder, store, "big.pdf", send=False))["full_path"]
    assert await why("folder") == ("not_a_file", "folder is not a file any more.")
    said = "outside.md lies outside the project, so it opens only on the computer."
    assert await why(str(outside)) == ("boundary_refusal", said)
    assert (await _opens(folder, store, str(outside), send=False))["full_path"] == str(outside)
    code, message = await why(odd)
    assert code == "file_missing"
    assert not {"\u202e", "\n"} & set(message)


@posix
async def test_a_link_out_of_the_project_is_not_sent(folder: Folder, store: ArtifactStore) -> None:
    outside = folder.top.parent / "outside.md"
    outside.write_text("x")
    os.symlink(outside, folder.top / "link.md")
    await _names(folder, "link.md")
    assert (await _opens(folder, store, "link.md"))["code"] == "boundary_refusal"


# ── "A first version is ready" ───────────────────────────────────────────


def _round(number: int, *result: str) -> TodoLoop:
    return TodoLoop(session_id="s", kind="review_started", round=number, result=list(result), seq=1)


def test_the_first_version_is_one_alert() -> None:
    alert = alert_for(_round(1, "site/index.html", "style.css"))
    assert alert is not None
    assert (alert.kind, alert.title) == ("first_version", "A first version is ready")
    assert alert.text == "index.html. It is still being checked."
    said = "A first version is ready: index.html. It is still being checked."
    assert message_for(_round(1, "site/index.html")) == said
    for event in (_round(1), _round(2), TodoLoop(session_id="s", kind="goal_set", seq=1)):
        assert alert_for(event) is None
        assert message_for(event) is None
