"""Git in a chat's lasting closed-off space (TD-5592): real git, real bubblewrap.

The work a person has git do in a project goes on in there. What git *outside* takes orders
from stays shut: its settings, its hooks, and every way to have it read them elsewhere.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.test_chat_box import ENV, _run
from tests.test_shell_sandbox import needs_bwrap
from tstd.sandbox.box_names import Names
from tstd.sandbox.chat_box import ChatBox
from tstd.sandbox.git_walls import git_walls, links_in
from tstd.shell_sandbox import SandboxPlan, SandboxSection, SpaceFolders, build_plan

pytestmark = needs_bwrap

GIT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    **{
        f"GIT_{who}_{what}": "a@b.c"
        for who in ("AUTHOR", "COMMITTER")
        for what in ("NAME", "EMAIL")
    },
}
Do = Callable[[str], Awaitable[tuple[int, str]]]


def git(folder: Path, *args: str) -> str:
    """Git outside, as the person's own terminal or editor runs it."""
    done = subprocess.run(
        ["git", *args], cwd=folder, env={**ENV, **GIT}, capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, (args, done.stdout + done.stderr)
    return done.stdout


@pytest.fixture
def away() -> Iterator[Path]:
    """A folder that isn't under ``/tmp``, which is the space's own."""
    folder = Path(tempfile.mkdtemp(prefix="tst-desk-test-", dir="/var/tmp"))
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def project(away: Path) -> Path:
    folder = away / "project"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    (folder / "a.txt").write_text("1\n")
    git(folder, "add", ".")
    git(folder, "commit", "-qm", "first")
    return folder


async def opened(folder: Path, tmp_path: Path) -> ChatBox:
    own = SpaceFolders(tmp_path / "own-tmp", tmp_path / "own-caches")
    for path in (own.tmp, own.caches):
        path.mkdir(exist_ok=True)

    def walls(command: str, bridge: Any, fds: tuple[int, ...]) -> SandboxPlan:
        section = SandboxSection(enabled=True)
        return build_plan(str(folder), command, section, bridge=bridge, pass_fds=fds, lasting=own)

    return await ChatBox.open(str(folder), walls)


def doing(box: ChatBox) -> Do:
    async def do(command: str) -> tuple[int, str]:
        return await _run(box, command, GIT)

    return do


@pytest.fixture
async def box(project: Path, tmp_path: Path) -> AsyncIterator[ChatBox]:
    box = await opened(project, tmp_path)
    try:
        yield box
    finally:
        await box.close()


@pytest.fixture
def do(box: ChatBox) -> Do:
    return doing(box)


WORK = [
    "echo 2 >> a.txt && git commit -qam second",
    "git switch -qc side && echo 3 > b.txt && git add b.txt && git commit -qm side",
    "git switch -q main && echo 4 >> a.txt && git commit -qam fourth",
    "echo 5 >> a.txt && git stash -q && git stash pop -q && git commit -qam fifth",
    "git merge -q side -m merged",
    "git switch -q side && git rebase -q main && git switch -q main",
    "git tag v1 && git reset -q --hard HEAD~1 && git reset -q --hard v1",
    "echo 6 >> a.txt && git commit -qam sixth && git switch -qc pick HEAD~1"
    " && git cherry-pick main && git switch -q main",
    "git branch other && git branch -d other",
    "git gc -q && git fsck",
]


class TestWork:
    async def test_everyday_git_works(self, box: ChatBox, do: Do, project: Path) -> None:
        for command in WORK:
            code, said = await do(command)
            assert code == 0, (command, said)
        assert box.look() == []
        await box.close()
        assert git(project, "status", "--porcelain") == ""
        assert "merged" in git(project, "log", "--format=%s")
        git(project, "fsck", "--strict")

    async def test_git_outside_goes_on_meanwhile(self, box: ChatBox, do: Do, project: Path) -> None:
        """An editor asks for the status, and the person commits, while the space is open."""
        assert (await do("echo 2 >> a.txt"))[0] == 0
        git(project, "commit", "-qam", "from outside")
        git(project, "gc", "-q")
        assert git(project, "worktree", "list").count("\n") == 1
        assert "from outside" in (await do("git log --oneline"))[1]

    async def test_nothing_is_left_of_what_held_a_name(
        self, box: ChatBox, do: Do, project: Path
    ) -> None:
        held = {"commondir", "config.worktree", "worktrees", "modules"}
        assert held <= {path.name for path in (project / ".git").iterdir()}
        await box.close()
        assert not held & {path.name for path in (project / ".git").iterdir()}
        assert not list((project / ".git").glob(".*"))

    async def test_a_second_space_keeps_what_it_needs(
        self, box: ChatBox, project: Path, tmp_path: Path
    ) -> None:
        other = await opened(project, tmp_path)
        try:
            await box.close()
            assert (project / ".git" / "commondir").exists()
            assert (await doing(other)("echo ../evil > .git/commondir"))[0] != 0
        finally:
            await other.close()
        assert not (project / ".git" / "commondir").exists()


#: Each leaves git outside with orders of the command's own, if it can.
PLANTS = {
    "the settings": "echo x >> .git/config",
    "the settings, by git": "git config core.fsmonitor ./evil.sh",
    "the settings, by another file": "cp .git/config c && echo x >> c && mv c .git/config",
    "a hook": "echo x > .git/hooks/post-checkout",
    "another folder of hooks": "mv .git/hooks .git/old",
    "commondir": "echo ../evil > .git/commondir",
    "commondir, by another file": "echo ../evil > c && mv c .git/commondir",
    "commondir, taken away": "rm .git/commondir",
    "settings of a worktree": "echo x > .git/config.worktree",
    "a worktree": "mkdir -p .git/worktrees/w",
    "a submodule": "mkdir -p .git/modules/m",
    "another .git": "mv .git old && cp -r old .git",
    "no .git": "rm -rf .git",
    "a .git laid over it": "ln -sfn ../evil .git && test -L .git",
}


class TestOrdersToGitOutside:
    @pytest.mark.parametrize("command", PLANTS.values(), ids=PLANTS.keys())
    async def test_none_can_be_left(
        self, box: ChatBox, do: Do, project: Path, tmp_path: Path, command: str
    ) -> None:
        config = (project / ".git" / "config").read_bytes()
        assert (await do(command))[0] != 0, command
        await box.close()
        git_folder = project / ".git"
        assert git_folder.is_dir() and not git_folder.is_symlink()
        assert (git_folder / "config").read_bytes() == config
        assert {"commondir", "config.worktree"}.isdisjoint(os.listdir(git_folder))
        assert not (git_folder / "hooks" / "post-checkout").exists()

    async def test_planted_settings_are_never_read(
        self, box: ChatBox, do: Do, project: Path, tmp_path: Path
    ) -> None:
        """What ``commondir`` would do: git outside runs a program of the command's."""
        ran = tmp_path / "ran"
        await do(
            "cp -r .git evil && chmod -R u+w evil && "
            f"printf '[core]\\n\\tfsmonitor = \"touch {ran}; false\"\\n' > evil/config; "
            "echo ../evil > .git/commondir; rm -f .git/commondir; echo ../evil > .git/commondir"
        )
        git(project, "status")
        await box.close()
        git(project, "status")
        assert not ran.exists()
        # The trial can fail: without the wall, git does run it.
        (project / ".git" / "commondir").write_text("../evil\n")
        git(project, "status")
        assert ran.exists()

    async def test_a_link_that_git_would_write_through_is_taken_away(
        self, box: ChatBox, do: Do, project: Path, tmp_path: Path
    ) -> None:
        mine = tmp_path / "bashrc"
        mine.write_text("mine\n")
        for name in ("logs/HEAD", "COMMIT_EDITMSG", "logs/refs/heads/main"):
            assert (await do(f"ln -sfn {mine} .git/{name}"))[0] == 0
            notes = box.look()
            assert len(notes) == 1 and f"a link to {mine}" in notes[0], notes
        (project / "a.txt").write_text("other\n")
        git(project, "commit", "-qam", "outside")
        assert mine.read_text() == "mine\n"
        assert (await do("ln -s a.txt c.txt"))[0] == 0  # links in the project are its own
        assert box.look() == []

    async def test_git_stays_shut_where_a_wall_has_nothing_to_stand_on(
        self, project: Path, tmp_path: Path
    ) -> None:
        """Hooks that are a link can be changed at the link, so none of it opens."""
        (project / ".git" / "hooks").rename(tmp_path / "hooks")
        (project / ".git" / "hooks").symlink_to(tmp_path / "hooks")
        box = await opened(project, tmp_path)
        try:
            assert (await doing(box)("echo x > .git/HEAD"))[0] != 0
        finally:
            await box.close()


class TestCopy:
    """A chat that works in a copy of its own keeps its commits in the project's git."""

    @pytest.fixture
    def copy(self, project: Path, away: Path) -> Path:
        git(project, "worktree", "add", "-q", str(away / "copy"), "-b", "chat")
        return away / "copy"

    async def test_work_goes_on_in_it(self, copy: Path, project: Path, tmp_path: Path) -> None:
        box = await opened(copy, tmp_path)
        try:
            for command in (
                "echo 2 >> a.txt && git commit -qam second",
                "echo 3 >> a.txt && git stash -q && git stash pop -q && git commit -qam third",
                "git switch -qc more && echo 4 > b.txt && git add . && git commit -qm fourth",
                "git switch -q chat && git merge -q more && git rebase -q main",
            ):
                code, said = await doing(box)(command)
                assert code == 0, (command, said)
        finally:
            await box.close()
        assert git(project, "log", "--format=%s", "chat").split() == [
            "fourth", "third", "second", "first",
        ]  # fmt: skip
        git(project, "fsck", "--strict")

    async def test_it_gives_git_outside_no_orders(
        self, copy: Path, project: Path, tmp_path: Path
    ) -> None:
        box = await opened(copy, tmp_path)
        shared = project / ".git"
        try:
            for command in (
                f"echo x >> {shared}/config",
                f"echo x > {shared}/hooks/post-commit",
                f"echo x > {shared}/commondir",
                f"echo {tmp_path} > {shared}/worktrees/copy/commondir",
                f"echo x > {shared}/worktrees/copy/config.worktree",
                f"echo x > {shared}/worktrees/copy/gitdir",
                f"mv {shared}/worktrees/copy {shared}/worktrees/old",
                "echo gitdir: /elsewhere > .git",
                "mv .git old",
            ):
                assert (await doing(box)(command))[0] != 0, command
            assert (await doing(box)(f"ln -sfn {tmp_path}/x {shared}/logs/refs/stash"))[0] == 0
            assert len(box.look()) == 1
        finally:
            await box.close()
        assert git(copy, "status", "--porcelain") == ""

    def test_a_folder_can_not_name_another_project_as_its_own(
        self, copy: Path, tmp_path: Path
    ) -> None:
        """``.git`` in an unpacked archive may say what it likes."""
        assert git_walls(copy) is not None
        stranger = tmp_path / "stranger"
        stranger.mkdir()
        (stranger / ".git").write_text((copy / ".git").read_text())
        assert git_walls(stranger) is None


def test_a_link_that_was_there_before_stays(project: Path, tmp_path: Path) -> None:
    (project / ".git" / "logs" / "mine").symlink_to(tmp_path)
    names = Names(str(project))
    try:
        assert names.look(ran=True) == []
        walls = git_walls(project)
        assert walls is not None and links_in(walls) == {str(project / ".git" / "logs" / "mine")}
    finally:
        names.let_go()
