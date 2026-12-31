"""A file that was moved holds the words of everybody who wrote in it before (TD-5585, W2A-1)."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from tests.undo_chat import Chat
from tstd import undo_back, undo_big, undo_plan
from tstd.protocol import FilesRestored
from tstd.step_back import step_back
from tstd.undo_store import close_all

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the commands are sh's")

MINE = "old line\n" + "".join(f"my line {n}\n" for n in range(1, 4))
NewChat = Callable[[], Chat]


@pytest.fixture(params=[False, True], ids=["plain", "git"])
def project(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    top = tmp_path / "project"
    for name, text in {
        "notes.txt": "old line\n",
        "other.txt": "other\n",
        "archive/.keep": "",
        "docs/plan.md": "plan\n",
        "docs/more.md": "more\n",
    }.items():
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_text(text)
    if request.param:
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "one"]):
            subprocess.run(
                ["git", "-c", "user.name=A", "-c", "user.email=a@example.com", *args],
                cwd=top,
                check=True,
            )
    return top


@pytest.fixture
async def new_chat(project: Path, tmp_path: Path) -> AsyncIterator[NewChat]:
    chats: list[Chat] = []

    def make() -> Chat:
        chats.append(Chat(project, tmp_path / "data"))
        return chats[-1]

    yield make
    for chat in chats:
        await chat.undo.settle()
    close_all(tmp_path / "data")


def files(top: Path) -> dict[str, str]:
    return {
        str(p.relative_to(top)): p.read_text(errors="replace")
        for p in sorted(top.rglob("*"))
        if p.is_file() and not {".git", ".tst"} & set(p.parts)
    }


async def by_hand(chat: Chat, path: str, text: str | bytes) -> None:
    await chat.undo.settle()
    full = chat.top / path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_bytes(text if isinstance(text, bytes) else text.encode())


async def runs(chat: Chat, command: str) -> None:
    done = await chat.shell(command)
    assert done.status == "success", done.output
    await chat.undo.settle()


def row(preview: dict[str, Any], path: str) -> tuple[str, bool, bool] | None:
    """What the list says of a file: what is done, whether it waits for a tick, whose words stay."""
    found = [f for f in preview["files"] if f["path"] == path]
    return next(((f["change"], f["hand_edited"], f["keeps_others"]) for f in found), None)


# ── What the person wrote is back at its old place ───────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "mv notes.txt archive/notes.txt",
        "mv notes.txt archive/notes.txt && echo agent >> archive/notes.txt",
        "cp notes.txt archive/notes.txt; rm notes.txt",
        "cat notes.txt >> other.txt; rm notes.txt",
        "gzip -c notes.txt > archive/notes.gz; rm notes.txt",
        "sed 's/^/  /; s/line/LINE/' notes.txt > archive/notes.txt; rm notes.txt",
        "rm notes.txt",
    ],
)
async def test_the_persons_words_come_back_where_they_were(
    new_chat: NewChat, project: Path, command: str
) -> None:
    chat, was = new_chat(), files(project)
    await chat.says("m1")
    await by_hand(chat, "notes.txt", MINE)
    await runs(chat, command)
    now = files(project)

    preview = await chat.asks("m1")
    assert row(preview, "notes.txt") == ("recreate", False, True)
    done = await chat.restores(preview)
    assert files(project) == {**was, "notes.txt": MINE}
    await chat.restores(await chat.asks("m1", undoes=done.seq))
    assert files(project) == now


async def test_after_copying_and_deleting_in_two_calls(new_chat: NewChat, project: Path) -> None:
    chat, was = new_chat(), files(project)
    await chat.says("m1")
    await by_hand(chat, "notes.txt", MINE)
    await runs(chat, "cp notes.txt archive/copy.txt")
    await runs(chat, "rm notes.txt")
    await chat.restores(await chat.asks("m1"))
    assert files(project) == {**was, "notes.txt": MINE}


async def test_a_renamed_folder(new_chat: NewChat, project: Path) -> None:
    chat, was = new_chat(), files(project)
    await chat.says("m1")
    await by_hand(chat, "docs/plan.md", MINE)
    await runs(chat, "mv docs manual")
    await chat.restores(await chat.asks("m1"))
    assert files(project) == {**was, "docs/plan.md": MINE}


@pytest.mark.parametrize(
    "command",
    [
        "mv new.txt archive/new.txt",
        "rm new.txt",
        "gzip new.txt",
        "mv new.txt archive; gzip archive/new.txt",
    ],
)
async def test_a_new_file_of_the_persons(new_chat: NewChat, project: Path, command: str) -> None:
    """It wasn't there at the message, and isn't at its place now: it comes back all the same."""
    chat, was = new_chat(), files(project)
    await chat.says("m1")
    await by_hand(chat, "new.txt", MINE)
    (project / "new.txt").chmod(0o750)
    await runs(chat, command)
    preview = await chat.asks("m1")
    assert row(preview, "new.txt") == ("recreate", False, True)
    await chat.restores(preview)
    assert files(project) == {**was, "new.txt": MINE}
    assert (project / "new.txt").stat().st_mode & 0o777 == 0o750


async def test_another_chats_words_too(new_chat: NewChat, project: Path) -> None:
    chat, other, was = new_chat(), new_chat(), files(project)
    await chat.says("m1")
    await other.says("b1")
    await runs(other, "echo 'my line 1' >> notes.txt; echo 'my line 2' > new.txt")
    await runs(chat, "mv notes.txt archive/notes.txt; mv new.txt archive/new.txt")
    await chat.restores(await chat.asks("m1"))
    assert files(project) == {**was, "notes.txt": "old line\nmy line 1\n", "new.txt": "my line 2\n"}


async def test_a_picture_and_a_link_of_the_persons(
    new_chat: NewChat, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(undo_big, "PLAIN_BYTES", 100_000)
    chat, picture = new_chat(), os.urandom(150_000)
    await chat.says("m1")
    await by_hand(chat, "small.png", b"\x89PNG\0" + bytes(range(256)))
    await by_hand(chat, "photo.png", picture)
    (project / "short").symlink_to("docs/plan.md")
    await runs(
        chat, "tar cf archive/all.tar small.png photo.png short; rm small.png photo.png short"
    )
    await chat.restores(await chat.asks("m1"))
    assert (project / "photo.png").read_bytes() == picture
    assert (project / "small.png").read_bytes()[:4] == b"\x89PNG"
    assert os.readlink(project / "short") == "docs/plan.md"
    assert not (project / "archive/all.tar").exists()


# ── Or they stay where they are now ──────────────────────────────────────


async def test_words_typed_at_the_new_place_stay_there(new_chat: NewChat, project: Path) -> None:
    chat = new_chat()
    await chat.says("m1")
    await runs(chat, "mv notes.txt archive/notes.txt")
    await by_hand(chat, "archive/notes.txt", MINE)
    preview = await chat.asks("m1")
    assert row(preview, "archive/notes.txt") == ("delete", True, False)
    await chat.restores(preview)
    assert files(project)["archive/notes.txt"] == MINE


async def test_a_file_moved_on_after_typing(new_chat: NewChat, project: Path) -> None:
    """The place where they typed wasn't there at the message and isn't now."""
    chat = new_chat()
    await chat.says("m1")
    await runs(chat, "mv notes.txt archive/notes.txt")
    await by_hand(chat, "archive/notes.txt", MINE)
    await runs(chat, "mv archive/notes.txt docs/notes.txt")
    await chat.restores(await chat.asks("m1"))
    assert any(MINE in text for text in files(project).values())


async def test_a_file_the_person_deleted_leaves_its_text_where_the_agent_put_it(
    new_chat: NewChat, project: Path
) -> None:
    """Both places would be empty: the old one waits for a tick, and the new one goes."""
    chat = new_chat()
    await chat.says("m1")
    await runs(chat, "cp docs/plan.md docs/plan-2.md")
    await chat.undo.settle()
    (project / "docs/plan.md").unlink()
    preview = await chat.asks("m1")
    assert row(preview, "docs/plan-2.md") == ("delete", True, False)
    done = await chat.restores(preview)
    assert files(project)["docs/plan-2.md"] == "plan\n"
    assert set(done.left_alone) == {"docs/plan.md", "docs/plan-2.md"}


async def test_a_line_that_both_files_happen_to_have_holds_nothing_back(
    new_chat: NewChat, project: Path
) -> None:
    chat = new_chat()
    code = "import os\n" + "".join(f"my_{n} = {n}\n" for n in range(20))
    await by_hand(chat, "mine.py", code)
    await chat.says("m1")
    await runs(chat, "printf 'import os\\nprint(os.name)\\n' > made.py")
    (project / "mine.py").unlink()  # by hand
    preview = await chat.asks("m1")
    assert row(preview, "made.py") == ("delete", False, False)


# ── What an uncertain tick gives ─────────────────────────────────────────


async def test_a_tick_gives_back_words_that_a_command_wrote_over(
    new_chat: NewChat, project: Path
) -> None:
    """Typed and written over within one message: no message's files have them."""
    chat = new_chat()
    await chat.says("m1")
    await by_hand(chat, "notes.txt", MINE)
    await runs(chat, "echo agent > notes.txt")
    preview = await chat.asks("m1")
    assert row(preview, "notes.txt") == ("modify", True, True)
    await chat.restores(preview, "notes.txt")
    assert files(project)["notes.txt"] == MINE


async def test_a_file_as_it_was_whose_typed_words_are_gone(
    new_chat: NewChat, project: Path
) -> None:
    chat = new_chat()
    await chat.says("m1")
    await by_hand(chat, "notes.txt", MINE)
    await runs(chat, "echo 'old line' > notes.txt")
    preview = await chat.asks("m1")
    assert row(preview, "notes.txt") == ("modify", True, True)
    await chat.restores(preview, "notes.txt")
    assert files(project)["notes.txt"] == MINE


async def test_what_came_and_went_by_the_agent_alone_is_not_listed(
    new_chat: NewChat, project: Path
) -> None:
    chat = new_chat()
    await chat.says("m1")
    await by_hand(chat, "mine.txt", "x\n")
    await chat.undo.settle()
    (project / "mine.txt").unlink()
    await runs(chat, "echo t > temp.txt; echo more >> other.txt")
    await runs(chat, "rm temp.txt; echo other > other.txt")
    assert (await chat.asks("m1"))["files"] == []


# ── Found by made-up histories (words_fuzz.py) ───────────────────────────


async def test_words_written_over_and_then_the_file_removed(
    new_chat: NewChat, project: Path
) -> None:
    """The file goes by a command, but what the person wrote had gone before that."""
    chat, was = new_chat(), files(project)
    await chat.says("m1")
    await by_hand(chat, "notes.txt", MINE)
    await runs(chat, "echo agent > notes.txt")
    await runs(chat, "rm notes.txt")
    await chat.restores(await chat.asks("m1"))
    assert files(project) == {**was, "notes.txt": MINE}


async def test_words_on_both_sides_of_a_write_over_them(new_chat: NewChat, project: Path) -> None:
    """The agent's part can't be told apart: a tick gives the file from before it."""
    chat = new_chat()
    await chat.says("m1")
    await by_hand(chat, "notes.txt", MINE)
    await runs(chat, "echo agent > notes.txt")
    await by_hand(chat, "notes.txt", "agent, and what I say to it\n")
    now = files(project)
    preview = await chat.asks("m1")
    found = row(preview, "notes.txt")
    assert found is not None and found[1:] == (True, False)
    await chat.restores(preview)
    assert files(project) == now
    done = await chat.restores(await chat.asks("m1"), "notes.txt")
    assert files(project)["notes.txt"] == MINE
    await chat.restores(await chat.asks("m1", undoes=done.seq))
    assert files(project) == now


async def test_a_restore_forgets_nothing_that_it_never_showed(
    new_chat: NewChat, project: Path
) -> None:
    """The later message's list doesn't name the file; the older one's still brings it back."""
    chat = new_chat()
    await chat.says("m1")
    await by_hand(chat, "notes.txt", MINE)
    await runs(chat, "echo agent > notes.txt")
    await chat.says("m2")
    await runs(chat, "echo more >> notes.txt")
    await chat.restores(await chat.asks("m2"))
    assert files(project)["notes.txt"] == "agent\n"
    await chat.restores(await chat.asks("m1"), "notes.txt")
    assert files(project)["notes.txt"] == MINE


@pytest.mark.parametrize("before_the_message", [True, False])
async def test_what_an_earlier_restore_brought_back_stays(
    new_chat: NewChat, project: Path, before_the_message: bool
) -> None:
    """To the older message, and on to the later one, at which the agent had removed the file."""
    chat, own = new_chat(), "a page of mine\n"
    if before_the_message:
        await chat.says("m0")
        await by_hand(chat, "mine.txt", own)
    await chat.says("m1")
    await by_hand(chat, "notes.txt", MINE)
    if not before_the_message:
        await by_hand(chat, "mine.txt", own)
    await runs(chat, "rm mine.txt; mv notes.txt archive/notes.txt; echo a > a.txt")
    await chat.says("m2")
    then = files(project)
    await runs(chat, "echo more >> other.txt")
    await chat.restores(await chat.asks("m1"))
    back = files(project)
    assert (back["mine.txt"], back["notes.txt"]) == (own, MINE) and "a.txt" not in back
    preview = await chat.asks("m2")
    assert row(preview, "mine.txt") == ("delete", True, False)
    await chat.restores(preview)
    now = files(project)
    assert now["mine.txt"] == own and MINE in (now.get("notes.txt"), now.get("archive/notes.txt"))
    preview = await chat.asks("m2")
    await chat.restores(preview, *(f["path"] for f in preview["files"]))
    assert files(project) == then


# ── A step that is taken back by itself ──────────────────────────────────


async def test_a_step_that_moved_a_file(new_chat: NewChat, project: Path) -> None:
    chat, was = new_chat(), files(project)
    await chat.says("m1")
    await runs(chat, "ls")
    await by_hand(chat, "notes.txt", MINE)
    await runs(chat, "echo index > index.txt; mv notes.txt archive/notes.txt")
    back = await step_back(chat.session, ["call_2"])
    assert files(project) == {**was, "notes.txt": MINE}
    assert (sorted(back.undone), back.why) == (
        ["archive/notes.txt", "index.txt", "notes.txt"],
        None,
    )


async def test_a_step_names_a_moved_file_that_it_leaves(new_chat: NewChat, project: Path) -> None:
    chat = new_chat()
    await chat.says("m1")
    await runs(chat, "mv notes.txt archive/notes.txt")
    await by_hand(chat, "archive/notes.txt", MINE)
    await runs(chat, "mv archive/notes.txt docs/notes.txt; echo index > index.txt")
    back = await step_back(chat.session, ["call_1"])
    assert any(MINE in text for text in files(project).values())
    assert "index.txt" in back.undone and "index.txt" not in files(project)


# ── A save in the moment of the restore (W2A-9) ──────────────────────────


def left(done: FilesRestored) -> dict[str, str]:
    return {file.path: file.why for file in done.not_done}


async def test_a_save_after_the_plan_was_made_again_stays(
    new_chat: NewChat, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store looks once more before it writes, and takes nothing new as known."""
    chat = new_chat()
    await chat.says("m1")
    await runs(chat, "echo agent >> notes.txt; echo agent >> other.txt; echo new > new.txt")
    preview = await chat.asks("m1")
    real = undo_plan.plan_undo

    async def then_saved(*args: Any) -> Any:
        plan = await real(*args)
        for name in ("notes.txt", "new.txt"):
            (project / name).write_text(MINE)
        return plan

    monkeypatch.setattr(undo_plan, "plan_undo", then_saved)
    done = await chat.restores(preview)
    now = files(project)
    assert (now["notes.txt"], now["new.txt"], now["other.txt"]) == (MINE, MINE, "other\n")
    assert left(done) == {"new.txt": "changed", "notes.txt": "changed"}


@pytest.mark.parametrize("how", ["renamed over", "written in place", "deleted", "made"])
async def test_a_save_between_the_last_look_and_the_writing_stays(
    new_chat: NewChat, project: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    chat = new_chat()
    await chat.says("m1")
    await runs(chat, "echo agent >> notes.txt; echo new > new.txt; rm other.txt")
    preview = await chat.asks("m1")
    path = "other.txt" if how == "made" else "notes.txt"
    real = undo_back.check_still

    def then_saved(place: Any, name: bytes, stamp: str | None) -> Any:
        found = real(place, name, stamp)
        if name == path.encode():
            full = project / path
            if how == "deleted":
                full.unlink()
            elif how == "renamed over":
                (project / ".swp").write_text(MINE)
                os.replace(project / ".swp", full)
            else:
                full.write_text(MINE)
        return found

    monkeypatch.setattr(undo_back, "check_still", then_saved)
    done = await chat.restores(preview)
    now = files(project)
    assert now.get(path) == (None if how == "deleted" else MINE)
    assert left(done) == {path: "changed"}
    assert "new.txt" not in now and not [name for name in now if "tstd-undo" in name]


async def test_a_save_just_before_a_file_goes_stays(
    new_chat: NewChat, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = new_chat()
    await chat.says("m1")
    await runs(chat, "echo new > new.txt; echo new > new-2.txt")
    preview = await chat.asks("m1")
    real = undo_back.check_still

    def then_saved(place: Any, name: bytes, stamp: str | None) -> Any:
        found = real(place, name, stamp)
        if name == b"new.txt":
            (project / "new.txt").write_text(MINE)
        return found

    monkeypatch.setattr(undo_back, "check_still", then_saved)
    done = await chat.restores(preview)
    now = files(project)
    assert now["new.txt"] == MINE and "new-2.txt" not in now
    assert left(done) == {"new.txt": "changed"}


@pytest.mark.parametrize("path", ["notes.txt", "sub/new.txt"], ids=["put back", "deleted"])
async def test_a_save_that_had_just_begun_stays(
    new_chat: NewChat, project: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """The program has the file open, and writes when the restore has just taken its name."""
    chat = new_chat()
    await chat.says("m1")
    await runs(chat, "echo agent >> notes.txt; mkdir sub; echo new > sub/new.txt; rm other.txt")
    preview = await chat.asks("m1")
    writer = os.open(project / path, os.O_WRONLY | os.O_APPEND)
    its = [os.fstat(writer).st_ino]
    real = undo_back._is_known

    def then_writes(stamp: str | None, st: os.stat_result | None) -> bool:
        known = real(stamp, st)
        if st is not None and its == [st.st_ino]:
            its.clear()
            os.write(writer, MINE.encode())
            os.close(writer)
        return known

    monkeypatch.setattr(undo_back, "_is_known", then_writes)
    done = await chat.restores(preview)
    now = files(project)
    assert now[path].endswith(MINE) and left(done) == {path: "changed"}
    assert path not in (*done.restored, *done.removed)
    assert now["other.txt"] == "other\n" and not [name for name in now if "tstd-undo" in name]


async def test_the_undo_of_a_restore_looks_as_well(
    new_chat: NewChat, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = new_chat()
    await chat.says("m1")
    await runs(chat, "echo agent >> notes.txt; echo agent >> other.txt")
    done = await chat.restores(await chat.asks("m1"))
    preview = await chat.asks("m1", undoes=done.seq)
    real = undo_back.check_still

    def then_saved(place: Any, name: bytes, stamp: str | None) -> Any:
        found = real(place, name, stamp)
        if name == b"notes.txt":
            (project / "notes.txt").write_text(MINE)
        return found

    monkeypatch.setattr(undo_back, "check_still", then_saved)
    done = await chat.restores(preview)
    assert files(project)["notes.txt"] == MINE and "agent" in files(project)["other.txt"]
    assert left(done) == {"notes.txt": "changed"}


async def test_where_a_disk_cannot_exchange_two_names(
    new_chat: NewChat, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows, and some network disks: the check just before the writing counts there."""
    from tstd import undo_swap

    monkeypatch.setattr(undo_swap, "_call", lambda: None)
    chat, was = new_chat(), files(project)
    await chat.says("m1")
    await runs(chat, "echo agent >> notes.txt; echo new > new.txt; rm other.txt")
    done = await chat.restores(await chat.asks("m1"))
    assert files(project) == was and not done.not_done


def test_let_go_keeps_newer_user_save_when_old_fd_also_wrote_late(tmp_path: Path) -> None:
    """W3A-9: a newer user atomic save during _MOMENT is never overwritten by a late write swap."""
    from tstd.undo_scan import stamp_of

    proj = tmp_path / "proj"
    proj.mkdir()
    target = proj / "note.txt"
    target.write_text("old_by_agent", encoding="utf-8")
    stamp = stamp_of(os.lstat(target))
    fd = os.open(target, os.O_RDWR)
    try:
        hands = undo_back.Hands(os.fsencode(proj), lambda _p: None)
        hands.put(b"note.txt", stamp, undo_back.write_bytes(b"restored_version"), 0o644)
        # An old open fd writes late into the aside inode.
        os.write(fd, b"_late_write")
        # Meanwhile, the user atomically saves a newer version to note.txt.
        tmp_user = proj / "note.txt.user_tmp"
        tmp_user.write_text("PRECIOUS_USER_SAVE_2026", encoding="utf-8")
        os.replace(tmp_user, target)

        late = hands.look_again()
        hands.done()

        assert late == [b"note.txt"]
        assert target.read_text(encoding="utf-8") == "PRECIOUS_USER_SAVE_2026"
        assert not [p for p in proj.iterdir() if "tstd-undo" in p.name]
    finally:
        os.close(fd)
