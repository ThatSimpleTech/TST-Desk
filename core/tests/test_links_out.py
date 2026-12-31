"""The app writes in a project and not through a link that leads out of it (TD-5592).

A program in a chat's closed-off space can put links in the project, swap them for what the app
just looked at, and commit them. Outside, the app would write wherever they lead.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.test_worktree import git, make_repo, opened
from tstd import git_restore, worktree_results
from tstd.autonomy.ledger import DecisionLedger, LedgerEntry
from tstd.boundary_config import scaffold_workspace_config
from tstd.context.instructions import InstructionNameError, create_rule_file
from tstd.context_pins import PinOutsideError, save_pins
from tstd.memory_store import MEMORY_FILENAMES, scaffold_workspace_memory
from tstd.sandbox import git_outside
from tstd.scratch import ensure_scratch, scratch_dir
from tstd.tools import fs_edit, fs_write, write
from tstd.worktree_session import bring_back

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="closed-off spaces are Linux's")


class Chat:
    """What a file tool needs of a chat."""

    def __init__(self, workspace: Path) -> None:
        self.workspace_path = str(workspace)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A project where a chat's space was open, with a folder in it."""
    made = make_repo(tmp_path / "project")
    (made / "src").mkdir()
    (made / "src" / "a.txt").write_text("one\n", encoding="utf-8")
    git(made, "add", "src")
    git(made, "commit", "-qm", "src")
    git_outside.opens(tmp_path / "box", made)
    return made


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    """A folder of the person's, with a file named like one of the project."""
    folder = tmp_path / "home"
    folder.mkdir()
    (folder / "a.txt").write_text("mine\n", encoding="utf-8")
    return folder


def seen(folder: Path) -> dict[str, str]:
    return {
        p.relative_to(folder).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.rglob("*"))


def swaps(folder: Path, outside: Path) -> None:
    """What the program inside does: the folder is a link to the person's now."""
    folder.rename(folder.with_name(folder.name + ".was"))
    folder.symlink_to(outside)


def just_before(
    monkeypatch: pytest.MonkeyPatch, where: Any, name: str, does: Callable[[], None]
) -> None:
    """*does* happens once, when the app calls ``where.name`` on its way to the write."""
    real, left = getattr(where, name), [does]

    def called(*args: Any, **kwargs: Any) -> Any:
        if left:
            left.pop()()
        return real(*args, **kwargs)

    monkeypatch.setattr(where, name, called)


@pytest.mark.parametrize("edits", [False, True])
async def test_a_file_tool_writes_in_the_project_when_its_folder_is_swapped(
    repo: Path, outside: Path, monkeypatch: pytest.MonkeyPatch, edits: bool
) -> None:
    before = seen(outside)
    just_before(monkeypatch, write, "_enforce_memory_cap", lambda: swaps(repo / "src", outside))
    chat, path = Chat(repo), str(repo / "src" / "a.txt")

    with pytest.raises(OSError):
        if edits:
            await fs_edit(chat, path, "one", "two")
        else:
            await fs_write(chat, path, "two\n")

    assert seen(outside) == before


async def test_a_file_tool_goes_on_through_a_link_inside_the_project(repo: Path) -> None:
    (repo / "short").symlink_to("src")
    await fs_write(Chat(repo), str(repo / "short" / "new" / "b.txt"), "b\n")
    assert (repo / "src" / "new" / "b.txt").read_text(encoding="utf-8") == "b\n"


async def test_a_restore_writes_in_the_project_when_a_folder_is_swapped(
    repo: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before, good = seen(outside), git(repo, "rev-parse", "HEAD").strip()
    (repo / "src" / "a.txt").write_text("changed\n", encoding="utf-8")
    just_before(monkeypatch, git_restore, "checkout_eol", lambda: swaps(repo / "src", outside))

    await git_restore.restore_blobs(repo, good, ["src/a.txt"], env=dict(os.environ))

    assert seen(outside) == before
    assert (repo / "src.was" / "a.txt").read_text(encoding="utf-8") == "one\n"


async def test_a_result_of_a_copy_is_not_brought_through_a_swapped_folder(
    repo: Path, outside: Path, tmp_path: Path
) -> None:
    wt = await opened(repo, tmp_path)
    result = Path(wt.path) / "build" / "b.txt"
    result.parent.mkdir()
    result.write_text("built\n", encoding="utf-8")
    (repo / "build").mkdir()
    before = seen(outside)
    swaps(repo / "build", outside)  # after the look whether there is room

    assert not worktree_results._copy_all(["build/b.txt"], Path(wt.path), repo)
    assert seen(outside) == before


async def test_a_list_of_kept_files_that_a_command_made_up_is_not_followed(
    repo: Path, outside: Path, tmp_path: Path
) -> None:
    """The app puts such files back after it was killed; a command can write in the copy's git."""
    wt = await opened(repo, tmp_path)
    copy = Path(wt.path)
    private = Path(git(copy, "rev-parse", "--absolute-git-dir").strip())
    kept, before = private / "tst-desk-kept", seen(outside)
    kept.mkdir()
    way_out = "../" * len(copy.parts) + str(outside / "b.txt").lstrip("/")
    listed = [way_out, "AGENTS.md", ".tst/config.yaml"]
    (kept / "paths.json").write_text(json.dumps(listed), encoding="utf-8")
    for number in range(len(listed)):
        (kept / str(number)).write_text("made up\n", encoding="utf-8")

    await bring_back(wt)

    assert seen(outside) == before
    assert not (copy / "AGENTS.md").exists() and not (copy / ".tst" / "config.yaml").exists()


async def logs_a_decision(project: Path) -> None:
    said = 'shell {"command": "x; touch ran #"}'
    await DecisionLedger(project).append(LedgerEntry("B", said, "asked"))


#: The app's own file in ``.tst``, and what writes it.
OWN: dict[str, tuple[str, Callable[[Path], Any]]] = {
    "log": ("autonomy/DECISIONS.md", logs_a_decision),
    "notes": (f"memory/{MEMORY_FILENAMES[0]}", scaffold_workspace_memory),
    "pins": ("context/pins.yaml", lambda project: save_pins(project, [])),
    "rule": ("rules/style.md", lambda project: create_rule_file(project, "style")),
    "settings": ("config.yaml", scaffold_workspace_config),
    "scratch": ("scratch/.gitignore", lambda project: ensure_scratch(scratch_dir(project, "c"))),
}


@pytest.mark.parametrize("folder", [False, True])
@pytest.mark.parametrize("which", OWN)
async def test_the_apps_own_files_are_not_written_through_a_link_from_a_commit(
    repo: Path, outside: Path, which: str, folder: bool
) -> None:
    rel, writes = OWN[which]
    here = repo / ".tst" / rel
    if folder and here.parent == repo / ".tst":
        here.parent.symlink_to(outside)
    elif folder:
        (repo / ".tst").mkdir()
        here.parent.symlink_to(outside)
    else:
        here.parent.mkdir(parents=True)
        here.symlink_to(outside / "new.txt")
    before = names(outside)

    try:
        done = writes(repo)
        if done is not None and hasattr(done, "__await__"):
            await done
    except (InstructionNameError, PinOutsideError) as e:
        assert "a link that leads out of the project" in str(e)  # said to the person
    except OSError:
        assert which == "log"  # in the app's own log; the turn goes on

    assert names(outside) == before


async def test_a_persons_own_link_is_followed_where_no_space_was_open(
    tmp_path: Path, outside: Path
) -> None:
    project = tmp_path / "plain"
    (project / ".tst").mkdir(parents=True)
    (project / ".tst" / "memory").symlink_to(outside)
    assert scaffold_workspace_memory(project)
    assert set(MEMORY_FILENAMES) <= set(names(outside))


async def test_older_files_for_a_review_are_not_written_through_a_swapped_folder(
    repo: Path, outside: Path, tmp_path: Path
) -> None:
    """A review round lays out older versions in the chat's scratch folder (TD-5600), which is
    writable inside the space: swapping ``before`` for a link must write nothing outside."""
    from tests.undo_chat import attach_undo
    from tstd import before_files
    from tstd.session import Session
    from tstd.undo_store import close_all
    from tstd.work_points import JobPoints

    data = tmp_path / "data"
    session = Session(str(repo))
    attach_undo(session, data)
    points = JobPoints(session)
    try:
        point = await points.take()
        assert point is not None
        (repo / "src" / "a.txt").write_text("two\n", encoding="utf-8")
        scratch = session.scratch_path
        folder = before_files._made_anew(scratch)
        assert folder is not None
        before = seen(outside)
        swaps(folder, outside)
        assert not await points.lay_out(point, ["src/a.txt"], folder)
        assert seen(outside) == before
        # Dropping the older files never deletes outside when scratch itself is swapped.
        (outside / before_files.FOLDER).mkdir()
        (outside / before_files.FOLDER / "keep.txt").write_text("keep\n", encoding="utf-8")
        swaps(scratch, outside)
        await before_files.drop_before(session)
        assert (outside / before_files.FOLDER / "keep.txt").read_text(encoding="utf-8") == "keep\n"
    finally:
        close_all(data)


async def test_a_big_older_file_is_not_written_through_a_leaf_link(
    repo: Path, outside: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between ``clone`` and ``full_copy``, a leaf link at the target must not be followed."""
    from tests.undo_chat import attach_undo
    from tstd import before_files, undo_big
    from tstd.session import Session
    from tstd.undo_store import close_all
    from tstd.work_points import JobPoints

    data = tmp_path / "data"
    monkeypatch.setattr(undo_big, "BIG_BYTES", 1000)
    monkeypatch.setattr(undo_big, "room_for", lambda *_a: True)
    (repo / "src" / "a.txt").write_text("one-" * 1500, encoding="utf-8")
    session = Session(str(repo))
    attach_undo(session, data)
    points = JobPoints(session)
    try:
        point = await points.take()
        assert point is not None
        (repo / "src" / "a.txt").unlink()
        (repo / "src" / "a.txt").write_text("two-" * 1500, encoding="utf-8")
        folder = before_files._made_anew(session.scratch_path)
        assert folder is not None
        before = seen(outside)
        called: list[Path] = []

        def planted(_source: bytes, target: bytes) -> bool:
            called.append(Path(os.fsdecode(target)))
            Path(os.fsdecode(target)).symlink_to(outside / "a.txt")
            return False

        monkeypatch.setattr(undo_big, "clone", planted)
        assert not await points.lay_out(point, ["src/a.txt"], folder)
        assert called
        assert seen(outside) == before
    finally:
        close_all(data)


@pytest.mark.parametrize("with_space", [False, True], ids=["no_space", "with_space"])
async def test_open_own_refuses_in_project_symlinks_into_git_hooks(
    tmp_path: Path, with_space: bool
) -> None:
    """W3A-7 (+ grok_acp): open_own/write_own/leads_out never follow in-project symlinks."""
    from tstd.grok_acp import persist_prompt_images
    from tstd.held_folder import leads_out
    from tstd.memory_store import replace_memory_file

    proj = make_repo(tmp_path / f"proj_{with_space}")
    if with_space:
        git_outside.opens(tmp_path / "box", proj)
    hook = proj / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    orig = "#!/bin/sh\necho safe\n"
    hook.write_text(orig, encoding="utf-8")
    hook.chmod(0o755)

    (proj / ".tst" / "autonomy").mkdir(parents=True)
    dec = proj / ".tst" / "autonomy" / "DECISIONS.md"
    dec.symlink_to("../../.git/hooks/pre-commit")
    assert leads_out(dec, proj)
    with pytest.raises(OSError):
        await DecisionLedger(proj).append(LedgerEntry("B", "shell", "appended"))
    assert hook.read_text(encoding="utf-8") == orig

    (proj / ".tst" / "memory").mkdir(parents=True)
    mem = proj / ".tst" / "memory" / "MEMORY.md"
    mem.symlink_to("../../.git/hooks/pre-commit")
    assert leads_out(mem, proj)
    with pytest.raises(OSError):
        replace_memory_file(mem, "#!/bin/sh\necho PWNED\n", max_lines=200, by_user=False)
    assert hook.read_text(encoding="utf-8") == orig

    # Folder symlink inside .tst pointing to .git/hooks
    att_dir = proj / ".tst" / "attachments" / "s1"
    att_dir.parent.mkdir(parents=True)
    att_dir.symlink_to("../../.git/hooks")
    with pytest.raises(OSError):
        persist_prompt_images(str(proj), "s1", [("evil.sh", b"#!/bin/sh\n", "text/plain")])
    assert not (proj / ".git" / "hooks" / "evil.sh").exists()

    # Scratch folder symlink pointing to .git/hooks
    (proj / ".tst" / "scratch").symlink_to("../.git/hooks")
    assert not ensure_scratch(scratch_dir(proj, "s1"))
    assert not (proj / ".git" / "hooks" / ".gitignore").exists()


async def test_file_tools_hold_folder_in_symlinked_workspace(
    tmp_path: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W3A-11: symlinked workspace_path still goes through held() and blocks swapped folders."""
    real_proj = make_repo(tmp_path / "real_proj")
    (real_proj / "src").mkdir()
    (real_proj / "src" / "a.txt").write_text("one\n", encoding="utf-8")
    link_proj = tmp_path / "link_proj"
    link_proj.symlink_to(real_proj)

    called: list[tuple[Any, ...]] = []
    orig_held = write.held

    def spy_held(*args: Any, **kwargs: Any) -> Any:
        called.append(args)
        return orig_held(*args, **kwargs)

    monkeypatch.setattr(write, "held", spy_held)
    await fs_write(Chat(link_proj), str(real_proj / "sub" / "f.txt"), "hi\n")
    assert called, "fs_write bypassed held() for canonical target in symlinked workspace"
    assert (real_proj / "sub" / "f.txt").read_text(encoding="utf-8") == "hi\n"

    # Swapping src to outside right before write must be blocked even in symlinked workspace.
    before = seen(outside)
    just_before(
        monkeypatch, write, "_enforce_memory_cap", lambda: swaps(real_proj / "src", outside)
    )
    with pytest.raises(OSError):
        await fs_edit(Chat(link_proj), str(real_proj / "src" / "a.txt"), "one", "two")
    assert seen(outside) == before


def test_open_own_blocks_non_leaf_symlinks_under_walled_projects_and_dangling_parents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W5B-1 + check5-a #4: open_own never creates or writes through non-leaf symlinks inside
    a walled project or through a dangling parent symlink outside a walled project."""
    from tstd.held_folder import open_own

    # 1. Walled project with attacker-planted link_sub -> outside_escape (both non-existent deep
    #    subfolder and existing target folder).
    walled_proj = tmp_path / "walled_proj"
    walled_proj.mkdir()
    outside_escape = tmp_path / "outside_escape"
    (walled_proj / "link_sub").symlink_to(outside_escape)
    monkeypatch.setattr(git_outside, "_projects", set(git_outside._projects))
    monkeypatch.setattr(git_outside, "_shared", set(git_outside._shared))
    git_outside.opens(tmp_path / "box", walled_proj)

    evil_deep = walled_proj / "link_sub" / "deep"
    assert git_outside.has_walls(evil_deep)
    with pytest.raises(OSError):
        fd = open_own(evil_deep / ".tst" / "pwn.txt", evil_deep, os.O_WRONLY)
        os.close(fd)
    assert not outside_escape.exists()

    outside_escape.mkdir()
    evil_existing = walled_proj / "link_sub"
    assert git_outside.has_walls(evil_existing)
    with pytest.raises(OSError):
        fd = open_own(evil_existing / ".tst" / "pwn2.txt", evil_existing, os.O_WRONLY)
        os.close(fd)
    assert not (outside_escape / ".tst" / "pwn2.txt").exists()

    # 2. Non-walled project whose parent traverses a dangling symlink must not create the target.
    dangling_target = tmp_path / "dangling_parent_target"
    parent_link = tmp_path / "parent_link"
    parent_link.symlink_to(dangling_target)
    nested_top = parent_link / "proj"
    with pytest.raises(OSError):
        fd = open_own(nested_top / ".tst" / "x.txt", nested_top, os.O_WRONLY)
        os.close(fd)
    assert not dangling_target.exists()
