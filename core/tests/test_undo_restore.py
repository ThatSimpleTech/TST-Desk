""" "Restore files to here" from the undo store: what is shown, and what comes back (TD-5585)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from tests.undo_chat import Chat
from tstd import undo_look, undo_words
from tstd.autonomy.charter import Charter
from tstd.protocol import RestoreFiles
from tstd.restore_diff import is_name_only
from tstd.rewind_handlers import restore_files
from tstd.undo_store import close_all

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the commands are sh's")

NewChat = Callable[[], Chat]


def git(top: Path, *args: str) -> str:
    who = ("-c", "user.name=Ada", "-c", "user.email=ada@example.com")
    ran = subprocess.run(["git", "-C", str(top), *who, *args], capture_output=True, check=True)
    return ran.stdout.decode().strip()


@pytest.fixture
def project(tmp_path: Path) -> Path:
    top = tmp_path / "project"
    top.mkdir()
    (top / "a.txt").write_text("one\ntwo\nthree\nfour\nfive\n")
    (top / "b.txt").write_text("b\n")
    (top / "src").mkdir()
    (top / "src" / "main.py").write_text("print('one')\n")
    return top


@pytest.fixture
def repo(project: Path) -> Path:
    git(project, "init", "-q", "-b", "main")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "first")
    return project


@pytest.fixture
async def new_chat(project: Path, tmp_path: Path) -> AsyncIterator[NewChat]:
    chats: list[Chat] = []

    def make() -> Chat:
        chats.append(Chat(project, tmp_path / "data"))
        return chats[-1]

    yield make
    for chat in chats:
        await chat.session.shell_jobs.stop_all()
        await chat.undo.settle()
    close_all(tmp_path / "data")


def files(preview: dict[str, Any]) -> dict[str, tuple[str, str, bool]]:
    assert preview["type"] == "files_restore_preview", preview
    return {f["path"]: (f["change"], f["by"], f["hand_edited"]) for f in preview["files"]}


def entry(preview: dict[str, Any], path: str) -> dict[str, Any]:
    return next(f for f in preview["files"] if f["path"] == path)


# ── What the agent did comes back ────────────────────────────────────────


@pytest.mark.parametrize("with_git", [False, True])
async def test_what_commands_did_goes_back_and_comes_again(
    new_chat: NewChat, project: Path, with_git: bool, request: pytest.FixtureRequest
) -> None:
    if with_git:
        request.getfixturevalue("repo")
    chat = new_chat()
    was = chat.snapshot()
    await chat.says("first")
    await chat.shell("rm -r src; sed -i s/two/2/ a.txt; mkdir new; echo x > new/x.txt")
    await chat.calls("fs_write", path="b.txt", content="written\n")
    then = chat.snapshot()

    preview = await chat.asks("first")
    assert (preview["covers"], preview["not_covered"], preview["git_state"]) == ("project", [], [])
    assert files(preview) == {
        "a.txt": ("modify", "this", False),
        "b.txt": ("modify", "this", False),
        "new/x.txt": ("delete", "this", False),
        "src/main.py": ("recreate", "this", False),
    }
    assert [f["path"] for f in preview["files"] if not f["by_command"]] == ["b.txt"]
    assert "-two\n+2\n" in preview["diff"] and "-print('one')\n" in preview["diff"]
    assert chat.snapshot() == then, "a preview changes nothing"

    done = await chat.restores(preview)
    assert chat.snapshot() == was
    assert (done.restored, done.removed) == (["a.txt", "b.txt", "src/main.py"], ["new/x.txt"])
    assert done.root == chat.undo.folders[-1].path

    again = await chat.asks("first", undoes=done.seq)
    assert set(files(again)) == {"a.txt", "b.txt", "new/x.txt", "src/main.py"}
    assert not any(f["hand_edited"] for f in again["files"])
    undone = await chat.restores(again)
    assert chat.snapshot() == then and undone.undoes == done.seq
    back = await chat.asks("first", undoes=undone.seq)
    await chat.restores(back)
    assert chat.snapshot() == was


async def test_nothing_changed_is_nothing_to_restore(new_chat: NewChat) -> None:
    chat = new_chat()
    await chat.says("first")
    await chat.shell("echo x > x.txt; rm x.txt")
    preview = await chat.asks("first")
    assert (preview["files"], preview["git_state"], preview["diff"]) == ([], [], "")


# ── What others did stays, and is named ──────────────────────────────────


async def test_others_changes_are_named_and_stay(new_chat: NewChat, project: Path) -> None:
    chat, other = new_chat(), new_chat()
    await chat.says("first")
    await other.says("elsewhere")
    await chat.shell("echo mine > mine.txt")
    await other.calls("fs_write", path="theirs.txt", content="theirs\n")
    await other.undo.settle()
    (project / "hand.txt").write_text("by hand\n")

    preview = await chat.asks("first")
    assert files(preview) == {
        "hand.txt": ("delete", "hand", True),
        "mine.txt": ("delete", "this", False),
        "theirs.txt": ("delete", "other_chat", True),
    }
    assert entry(preview, "theirs.txt")["chats"] == [other.session.id]
    done = await chat.restores(preview, "theirs.txt")
    assert (done.removed, done.left_alone) == (["mine.txt", "theirs.txt"], ["hand.txt"])
    assert (project / "hand.txt").read_text() == "by hand\n"


async def test_typed_words_stay_and_the_agents_go(new_chat: NewChat, project: Path) -> None:
    chat = new_chat()
    await chat.says("first")
    await chat.shell("sed -i s/one/ONE/ a.txt")
    await chat.undo.settle()
    text = (project / "a.txt").read_text()
    (project / "a.txt").write_text(text.replace("five", "five, typed"))
    await chat.says("second")
    await chat.shell("sed -i 's/two/TWO/' a.txt")
    now = (project / "a.txt").read_text()

    preview = await chat.asks("first")
    assert files(preview) == {"a.txt": ("modify", "unsure", False)}
    assert entry(preview, "a.txt")["keeps_others"] is True
    assert "typed" not in "".join(
        line for line in preview["diff"].splitlines(True) if line[0] in "+-"
    )
    done = await chat.restores(preview)
    assert (project / "a.txt").read_text() == "one\ntwo\nthree\nfour\nfive, typed\n"
    await chat.restores(await chat.asks("first", undoes=done.seq))
    assert (project / "a.txt").read_text() == now


async def test_one_line_that_both_changed_is_the_persons_choice(
    new_chat: NewChat, project: Path
) -> None:
    chat = new_chat()
    await chat.says("first")
    await chat.shell("sed -i s/three/THREE/ a.txt")
    await chat.undo.settle()
    text = (project / "a.txt").read_text()
    (project / "a.txt").write_text(text.replace("THREE", "THREE!"))

    preview = await chat.asks("first")
    assert files(preview) == {"a.txt": ("modify", "unsure", True)}
    done = await chat.restores(preview)
    assert (done.left_alone, "THREE!" in (project / "a.txt").read_text()) == (["a.txt"], True)
    await chat.restores(await chat.asks("first"), "a.txt")
    assert (project / "a.txt").read_text() == "one\ntwo\nthree\nfour\nfive\n"


async def test_without_git_a_file_with_typed_words_stays_whole(
    new_chat: NewChat, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_git(*_args: object, **_more: object) -> None:
        raise FileNotFoundError("git")

    monkeypatch.setattr(undo_words, "run_git", no_git)
    chat = new_chat()
    await chat.says("first")
    await chat.shell("sed -i s/one/ONE/ a.txt; rm b.txt")
    await chat.undo.settle()
    with (project / "a.txt").open("a") as file:
        file.write("typed\n")
    preview = await chat.asks("first")
    assert files(preview) == {
        "a.txt": ("modify", "unsure", True),
        "b.txt": ("recreate", "this", False),
    }


async def test_a_file_changed_since_the_preview_stops_it_all(
    new_chat: NewChat, project: Path
) -> None:
    chat = new_chat()
    await chat.says("first")
    await chat.shell("rm b.txt; echo x > x.txt")
    preview = await chat.asks("first")
    (project / "x.txt").write_text("typed\n")
    msg = RestoreFiles(
        session_id=chat.session.id, turn_id="first", plan_id=preview["plan_id"], undoes=None
    )
    refused = await restore_files(chat.session, msg)
    assert refused is not None and '"restore_stale"' in refused
    assert not (project / "b.txt").exists()
    assert (project / "x.txt").read_text() == "typed\n"


# ── What is never shown, and what is not known ───────────────────────────


async def test_a_file_with_keys_is_shown_by_name_only(new_chat: NewChat, project: Path) -> None:
    (project / ".env").write_text("PIN=before-4711\n")
    chat = new_chat()
    await chat.says("first")
    await chat.shell("echo PIN=after-4712 > .env; echo z=after-4712 > plain.txt")
    preview = await chat.asks("first")
    assert files(preview)[".env"] == ("modify", "this", False)
    assert entry(preview, ".env")["name_only"] and not entry(preview, "plain.txt")["name_only"]
    assert "4711" not in str(preview) and "z=after-4712" in preview["diff"]
    assert ".env" not in preview["diff"]
    await chat.restores(preview)
    assert (project / ".env").read_text() == "PIN=before-4711\n"


@pytest.mark.parametrize(
    ("path", "hidden"),
    [
        (".env", True),
        ("web/.env.local", True),
        ("web\\.ENV", True),
        ("deploy/prod.env", True),
        ("keys/server.pem", True),
        ("environment.ts", False),
        ("src/env.py", False),
        ("a.env/readme.md", False),
    ],
)
def test_which_files_are_named_only(path: str, hidden: bool) -> None:
    assert is_name_only(path) is hidden


async def test_a_tools_folder_is_named_as_left_out(new_chat: NewChat, project: Path) -> None:
    (project / "package.json").write_text("{}\n")
    chat = new_chat()
    await chat.says("first")
    await chat.shell("mkdir -p node_modules/x; echo 1 > node_modules/x/i.js; echo x > x.txt")
    preview = await chat.asks("first")
    assert set(files(preview)) == {"x.txt"}
    assert preview["not_covered"] == [{"path": "node_modules", "why": "tool"}]


async def test_a_slow_folder_still_gives_the_agents_edits_back(
    new_chat: NewChat, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = new_chat()
    await chat.says("first")
    await chat.undo.settle()
    monkeypatch.setattr("tstd.undo_points.SLOW_LOOK_S", -1.0)
    await chat.shell("echo x > x.txt")
    await chat.says("second")
    await chat.calls("fs_write", path="b.txt", content="written\n")
    preview = await chat.asks("second")
    assert files(preview) == {"b.txt": ("modify", "this", False)}
    assert {"path": ".", "why": "slow"} in preview["not_covered"]
    await chat.restores(preview)
    assert (project / "b.txt").read_text() == "b\n"


async def test_a_file_that_cannot_come_back_is_named(
    new_chat: NewChat, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (project / "shut.txt").write_text("shut\n")
    (project / "shut.txt").chmod(0)
    chat = new_chat()
    await chat.says("first")
    await chat.shell("rm -f shut.txt b.txt")
    preview = await chat.asks("first")
    if not (lost := entry(preview, "shut.txt")["lost"]):
        pytest.skip("root reads every file")
    assert (lost, entry(preview, "shut.txt")["hand_edited"]) == ("read", True)
    done = await chat.restores(preview, "shut.txt")
    assert (done.restored, done.left_alone, done.not_done) == (["b.txt"], [], [])


# ── The project's git ────────────────────────────────────────────────────


async def test_git_goes_back_by_a_tick_of_its_own(
    new_chat: NewChat, repo: Path, project: Path
) -> None:
    first = git(project, "rev-parse", "HEAD")
    chat = new_chat()
    was, was_git = chat.snapshot(), git(project, "status", "--porcelain")
    await chat.says("first")
    commit = "git -c user.name=A -c user.email=a@example.com commit -qam"
    await chat.shell(f"git switch -qc feature; rm b.txt; {commit} one; echo > c.txt; git add c.txt")
    await chat.shell(f"{commit} two")
    second = git(project, "rev-parse", "HEAD")

    preview = await chat.asks("first")
    assert preview["git_state"] == [
        {
            "folder": "",
            "by": "this",
            "branch": "main",
            "branch_now": "feature",
            "commits": 2,
            "commits_back": 0,
        }
    ]
    done = await chat.restores(preview)
    assert chat.snapshot() == was
    assert (done.git_state, git(project, "rev-parse", "HEAD")) == ([], second)

    preview = await chat.asks("first")
    assert preview["files"] == [] and len(preview["git_state"]) == 1
    done = await chat.restores(preview, git_state=[""])
    assert done.git_state == [""]
    assert (git(project, "rev-parse", "HEAD"), git(project, "branch", "--show-current")) == (
        first,
        "main",
    )
    assert git(project, "status", "--porcelain") == was_git
    again = await chat.asks("first", undoes=done.seq)
    assert (again["git_state"][0]["commits_back"], again["git_state"][0]["commits"]) == (2, 0)
    await chat.restores(again, git_state=[""])
    assert git(project, "rev-parse", "HEAD") == second


async def test_what_git_writes_for_itself_is_no_change(new_chat: NewChat, repo: Path) -> None:
    chat = new_chat()
    await chat.says("first")
    # The app keeps a checkpoint of it on a branch of its own, and `status` writes the index anew.
    await chat.calls("fs_write", path="b.txt", content="written\n")
    await chat.shell("touch a.txt; git status; git diff")
    preview = await chat.asks("first")
    assert (list(files(preview)), preview["git_state"]) == (["b.txt"], [])


async def test_what_is_staged_is_a_change(new_chat: NewChat, repo: Path, project: Path) -> None:
    chat = new_chat()
    await chat.says("first")
    await chat.shell("echo new > a.txt; git add a.txt")
    preview = await chat.asks("first")
    (state,) = preview["git_state"]
    assert (state["commits"], state["commits_back"], state["branch_now"]) == (0, 0, "main")
    await chat.restores(preview, git_state=[""])
    assert git(project, "status", "--porcelain") == ""


# ── Where the store doesn't know the message ─────────────────────────────


async def test_a_freed_up_undo_falls_back_to_the_branch(
    new_chat: NewChat, repo: Path, project: Path
) -> None:
    chat = new_chat()
    await chat.says("first")
    await chat.shell("rm b.txt")
    await chat.says("second")
    await chat.calls("fs_write", path="a.txt", content="written\n")
    done = await chat.restores(await chat.asks("first"))
    await chat.restores(await chat.asks("first", undoes=done.seq))
    await asyncio.to_thread(chat.store.free_up)

    preview = await chat.asks("first")
    assert preview.get("covers") == "file_edits", preview
    assert [f["path"] for f in preview["files"]] == ["a.txt"]
    assert (await chat.asks("first", undoes=done.seq))["code"] == "restore_gone"


async def test_a_freed_up_undo_without_git_says_so(new_chat: NewChat) -> None:
    chat = new_chat()
    await chat.says("first")
    await chat.shell("rm b.txt")
    await chat.undo.settle()
    await asyncio.to_thread(chat.store.free_up)
    assert (await chat.asks("first"))["code"] == "rewind_unavailable"


async def test_an_unattended_run_once_it_is_over(new_chat: NewChat, project: Path) -> None:
    chat = new_chat()
    chat.session.autonomy = True
    chat.session.charter = Charter.model_construct()
    await chat.says("first")
    await chat.shell("rm b.txt")
    assert (await chat.asks("first"))["code"] == "rewind_autonomy"
    chat.session.autonomy_stop_reason = "iteration cap reached"
    await chat.restores(await chat.asks("first"))
    assert (project / "b.txt").exists()
    await asyncio.to_thread(chat.store.free_up)
    assert (await chat.asks("first"))["code"] == "rewind_run_unknown"


async def test_a_grok_chat(new_chat: NewChat, project: Path) -> None:
    chat = new_chat()
    chat.session.engine = "grok"
    await chat.says("first")
    await chat.undo.begins("grok turn")
    (project / "b.txt").unlink()
    chat.undo.ended("grok turn")
    await chat.restores(await chat.asks("first"))
    assert (project / "b.txt").exists()
    await asyncio.to_thread(chat.store.free_up)
    assert (await chat.asks("first"))["code"] == "rewind_grok"


async def test_a_look_that_fails_is_told(
    new_chat: NewChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = new_chat()
    await chat.says("first")
    await chat.shell("rm b.txt")
    await chat.undo.settle()

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(undo_look.Look, "whole", full)
    refused = await chat.asks("first")
    assert refused["code"] == "rewind_failed" and "disk" in refused["message"]
