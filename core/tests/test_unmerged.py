"""Files that git could not merge are named when the job ends (TD-5580)."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.chat_turns import Chat, named, say, shell, write
from tstd.protocol import TurnNeed
from tstd.unmerged import UNMERGED, UnmergedFiles

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

MERGED = "<html>both</html>\n"


def _git(root: Path, *args: str) -> None:
    who = ["-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *who, *args], cwd=root, check=True, capture_output=True)


def _merge(root: Path) -> None:
    subprocess.run(["git", "merge", "feature"], cwd=root, capture_output=True, check=False)


def _two_versions(root: Path, *files: str) -> None:
    """A project whose branches ``main`` and ``feature`` changed the same line of *files*."""
    root.mkdir(exist_ok=True)
    _git(root, "init", "-b", "main")
    for name in ("user.name", "user.email"):
        _git(root, "config", name, "t@example.com")
    _git(root, "config", "commit.gpgsign", "false")
    for branch, text in (("main", "old"), ("feature", "theirs"), ("main", "ours")):
        if text != "old":
            _git(root, "checkout", *(["-b"] if text == "theirs" else []), branch)
        for file in files:
            (root / file).write_text(f"<html>{text}</html>\n", encoding="utf-8")
        _git(root, "add", "-A")
        _git(root, "commit", "-m", text)


@pytest.fixture
async def chat(tmp_path: Path) -> AsyncIterator[Chat]:
    _two_versions(tmp_path, "page.html")
    chat = Chat(tmp_path, mode="off")
    yield chat
    await chat.close()


@pytest.mark.parametrize("command", ["git merge feature", "git merge feature 2>&1 | tail -3"])
async def test_a_merge_that_left_a_conflict_is_named(chat: Chat, command: str) -> None:
    ended = await chat.send("Merge the feature branch.", shell(command), say("I merged it."))
    assert ended.outcome == "unchecked"
    assert [(need.kind, need.text, need.reason) for need in ended.needs] == [
        ("left", "page.html", UNMERGED)
    ]


async def test_marks_that_were_committed_are_named(chat: Chat) -> None:
    """``git add -A`` tells git that all is well, and the page holds both versions."""
    lines = ("git merge feature | tail -3", "git add -A && git commit -m merged", "npm --version")
    ended = await chat.send("Merge it.", *map(shell, lines), say("I merged it."))
    assert ("left", "page.html") in named(ended)


async def test_a_conflict_that_was_solved_is_not_named(chat: Chat) -> None:
    ended = await chat.send(
        "Merge it.",
        shell("git merge feature | tail -3"),
        write(MERGED, "page.html"),
        shell("git add page.html && git commit -m merged"),
        say("I merged it."),
    )
    assert not [need for need in ended.needs if need.reason == UNMERGED]


async def test_a_merge_that_was_taken_back_leaves_nothing(chat: Chat) -> None:
    lines = ("git merge feature | tail -3", "git merge --abort")
    ended = await chat.send("Merge it.", *map(shell, lines), say("It cannot be merged."))
    assert not [need for need in ended.needs if need.reason == UNMERGED]


async def test_the_conflict_the_person_left_is_not_the_agents(chat: Chat) -> None:
    _merge(chat.root)
    ended = await chat.send(
        "Put notes.txt aside.",
        write("notes", "notes.txt"),
        shell("git stash push -- notes.txt; git checkout -- notes.txt"),
        say("Done."),
    )
    assert not [need for need in ended.needs if need.reason == UNMERGED]


async def test_a_project_in_a_folder_and_a_restart(tmp_path: Path) -> None:
    """The file is known by its place in the project, also when the turn goes on later."""
    web = tmp_path / "web"
    _two_versions(web, "page.html")
    files = UnmergedFiles()
    calls = [("shell", {"command": "cd web && git merge feature"})]
    await files.before(calls, tmp_path)
    _merge(web)
    await files.after(calls, tmp_path)
    assert files.left == [web / "page.html"]
    later = UnmergedFiles()
    later.go_on(files.place())
    assert later.left == files.left
    (web / "page.html").write_text(MERGED, encoding="utf-8")
    _git(web, "add", "page.html")
    await later.after([("fs_write", {"path": "x"})], tmp_path)
    assert later.left == []


# ── Under the jobs after it (TD-5605) ────────────────────────────────────

CONFLICT = [("left", "page.html", UNMERGED)]
MERGE = (shell("git merge feature | tail -3"), say("I merged it."))


def _told(needs: list[TurnNeed]) -> list[tuple[str, str, str | None]]:
    return [(need.kind, need.text, need.reason) for need in needs if need.reason == UNMERGED]


@pytest.mark.parametrize("restart", [False, True], ids=["", "after a restart"])
@pytest.mark.parametrize("message", ["continue", "Now give page.html a dark footer."])
async def test_a_conflict_stays_this_jobs_until_it_is_solved(
    chat: Chat, message: str, restart: bool
) -> None:
    await chat.send("Merge the feature branch.", *MERGE)
    for file in ("a.py", "b.py"):
        if restart:
            await chat.restart()
        ended = await chat.send(message, write(path=file), say(f"I wrote {file}."))
        assert (ended.outcome, _told(ended.needs)) == ("unchecked", CONFLICT)
        assert not ended.before
    solved = [write(MERGED, "page.html"), shell("git add page.html && git commit -m merged")]
    ended = await chat.send("continue", *solved, say("It is solved now."))
    assert not _told([*ended.needs, *ended.before])


async def test_another_job_names_it_once_as_from_before(chat: Chat) -> None:
    await chat.send("Merge the feature branch.", *MERGE)
    ended = await chat.send(
        "Write the opening hours into hours.py.", write(path="hours.py"), say("They are there.")
    )
    assert (_told(ended.needs), _told(ended.before)) == ([], CONFLICT)
    ended = await chat.send(
        "Write the prices of the shop into prices.py.", write(path="p.py"), say("There they are.")
    )
    assert not _told([*ended.needs, *ended.before])


async def test_words_alone_are_no_job_and_forget_nothing(chat: Chat) -> None:
    """A question between the two is no job. "Continue" with words alone names it, and the
    turn has no outcome."""
    await chat.send("Merge the feature branch.", *MERGE)
    ended = await chat.send("What does a merge do, and why?", say("It joins two branches."))
    assert (ended.outcome, ended.needs, ended.before) == (None, [], [])
    ended = await chat.send("continue", say("All is done."))
    assert (ended.outcome, _told(ended.before)) == (None, CONFLICT)
    ended = await chat.send("continue", write(path="a.py"), say("I wrote it."))
    assert _told(ended.needs) == CONFLICT


async def test_a_long_list_of_conflicts_is_taken_over_whole(tmp_path: Path) -> None:
    web = tmp_path / "web"
    names = [f"{n}.html" for n in range(8)]
    _two_versions(web, *names)
    _merge(web)
    files = UnmergedFiles()
    await files.carry("web/0.html, web/1.html and 6 more", tmp_path, own=True)
    assert files.left == [web / name for name in names]
    later = UnmergedFiles()
    await later.carry("web/0.html, web/gone.html", tmp_path, own=False)
    assert (later.left, later.older) == ([], [web / "0.html"])
    kept = UnmergedFiles()
    kept.go_on(later.place())
    (web / "0.html").write_text(MERGED, encoding="utf-8")
    _git(web, "add", "0.html")
    await kept.after([("fs_write", {"path": "x"})], tmp_path)
    assert kept.older == []
