"""Contents that went bad, that must be gone, or that somebody may still need (TD-5585)."""

from __future__ import annotations

import os
import sqlite3
import zlib
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.test_undo_room import age
from tests.undo_kit import Project
from tstd.undo_pack import Pack, digest
from tstd.undo_store import KEEP_DAYS, close_all
from tstd.undo_upkeep import expire


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Project]:
    p = Project(tmp_path)
    yield p
    close_all(p.data)


def small(p: Project) -> list[Path]:
    """The files of the project's pack that hold small contents."""
    return sorted(p.store.room.folder.glob("packs/*/small/*"))


def spoil(p: Project, data: str) -> None:
    """The bytes of one content are zeros now, as after a power cut."""
    held = p.store._open()[1]
    seg, at, length = held.pack.db.execute(
        "select seg, at, len from small where hash=?", (digest(data.encode()),)
    ).fetchone()
    with open(held.pack._path(seg), "r+b") as handle:
        handle.seek(at)
        handle.write(bytes(length))


def test_a_content_that_went_bad_is_named(project: Project) -> None:
    project.write("a", "the old words")
    start = project.turn()
    end = project.call(lambda: project.write("a", "new"))
    spoil(project, "the old words")
    (change,) = project.changed(start, end)
    assert change.lost == "gone"
    kept = project.store.look(start, "a")
    assert kept is not None and kept.lost == "gone"
    done = project.store.put_back("A", 9, start, ["a"])
    assert dict(done.not_done) == {"a": "gone"} and project.text("a") == "new"


def test_a_content_that_went_bad_is_taken_in_again(project: Project) -> None:
    project.write("a", "the same words")
    start = project.turn()
    spoil(project, "the same words")
    assert project.store.read(start, "a") is None
    project.write("b", "the same words")
    assert project.store.read(project.turn(), "b") == b"the same words"
    assert project.store.read(start, "a") == b"the same words"


def test_what_an_undo_writes_over_can_come_back_though_its_kept_copy_went_bad(
    project: Project,
) -> None:
    project.write("a", "the old words")
    start = project.turn()
    project.write("a", "typed by hand")
    project.turn()
    spoil(project, "typed by hand")
    done = project.store.put_back("A", 9, start, ["a"])
    assert done.written == ("a",) and project.text("a") == "the old words"
    back = project.store.put_back("A", 10, done.before, ["a"])
    assert back.written == ("a",) and project.text("a") == "typed by hand"


def old_value(p: Project) -> bytes:
    """An ``.env`` changed long ago, and much else that is kept: the pack is far from half dead."""
    secret = os.urandom(200).hex().encode()
    p.write("much", os.urandom(200_000))
    p.write(".env", secret)
    p.turn()
    after = p.call(lambda: p.write(".env", "NAME=new"))
    p.turn()
    assert _found(p, secret)
    age(p, KEEP_DAYS + 1, after - 1)
    return secret


def _found(p: Project, secret: bytes) -> bool:
    packed = zlib.compress(secret, 1)
    texts = [f.read_bytes() for f in p.store.room.folder.rglob("*") if f.is_file()]
    return any(secret in text or packed[2:-4] in text for text in texts)


def test_nothing_is_left_of_a_content_after_thirty_days(project: Project) -> None:
    secret = old_value(project)
    expire(project.data)
    assert not _found(project, secret)
    assert project.text(".env") == "NAME=new"
    last = project.turn()
    assert project.store.read(last, "much") == (project.top / "much").read_bytes()


def test_nor_when_the_app_was_killed_just_then(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = old_value(project)

    def killed(self: Pack) -> None:
        raise OSError(5, "killed here")

    with monkeypatch.context() as patch:
        patch.setattr(Pack, "_wipe", killed)
        expire(project.data)
    assert _found(project, secret)
    close_all(project.data)
    last = project.turn()
    assert not _found(project, secret)
    assert project.store.read(last, "much") == (project.top / "much").read_bytes()


def test_what_a_kill_left_behind_in_the_pack_is_cut_off(project: Project) -> None:
    project.write("a", "a")
    project.turn()
    close_all(project.data)
    (pack,) = small(project)
    size = pack.stat().st_size
    with open(pack, "ab") as handle:
        handle.write(b"written, and never entered")
    project.write("a", "b")
    point = project.turn()
    assert project.store.read(point, "a") == b"b"
    assert small(project)[0].stat().st_size < size + 20


def test_contents_stay_while_an_index_that_may_name_them_cannot_be_read(
    project: Project, tmp_path: Path
) -> None:
    """Two copies of a repository share a pack; a newer app wrote the index of one."""
    (project.top / ".git/worktrees/copy").mkdir(parents=True)
    project.write(".git/HEAD", "ref: refs/heads/main\n")
    project.write(".git/worktrees/copy/commondir", "../..\n")
    copy = Project(tmp_path, "copy", "B")
    copy.write(".git", f"gitdir: {project.top / '.git/worktrees/copy'}\n")
    copy.write("own", "only the copy has this")
    start = copy.turn()
    project.turn()
    assert copy.store._pack == project.store._pack
    copy.store.close()
    index = copy.store.room.index_folder(copy.store.key) / "index.db"

    def version(number: int) -> None:
        with sqlite3.connect(index) as db:
            db.execute(f"pragma user_version={number}")
        db.close()

    version(99)
    project.store.free_up()
    version(1)
    assert copy.store.read(start, "own") == b"only the copy has this"
