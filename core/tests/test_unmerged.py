"""Files that git could not merge are named when the job ends (TD-5580)."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.chat_turns import Chat, named, say, shell, write
from tstd.unmerged import UNMERGED, UnmergedFiles

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

MERGED = "<html>both</html>\n"


def _git(root: Path, *args: str) -> None:
    who = ["-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *who, *args], cwd=root, check=True, capture_output=True)


def _merge(root: Path) -> None:
    subprocess.run(["git", "merge", "feature"], cwd=root, capture_output=True, check=False)


def _two_versions(root: Path, file: str) -> None:
    """A project whose branches ``main`` and ``feature`` changed the same line of *file*."""
    root.mkdir(exist_ok=True)
    _git(root, "init", "-b", "main")
    for name in ("user.name", "user.email"):
        _git(root, "config", name, "t@example.com")
    _git(root, "config", "commit.gpgsign", "false")
    for branch, text in (("main", "old"), ("feature", "theirs"), ("main", "ours")):
        if text != "old":
            _git(root, "checkout", *(["-b"] if text == "theirs" else []), branch)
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
