"""Nobody plants a guarded name from a chat's lasting closed-off space (TD-5592).

A process that a command leaves behind goes on after the command's own check.
In a project without ``.git`` it could make one whose settings start a program,
and git outside ran it; the next space took the planted files for real ones.
And what a person does to such a name must stay the person's.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.test_chat_box import ENV, _run, _serve, _wait_for, _walls
from tests.test_chat_box import box as box
from tests.test_chat_box import ws as ws
from tests.test_shell_sandbox import needs_bwrap
from tstd import shell_sandbox
from tstd.sandbox import box_names
from tstd.sandbox.chat_box import ChatBox
from tstd.shell_sandbox import GuardSnapshot

pytestmark = needs_bwrap


def _git(ws: Path, *args: str) -> str:
    # Whatever repository the tests' own folder may lie in.
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(ws.parent)}
    done = subprocess.run(
        ["git", *args], cwd=ws, env=env, capture_output=True, text=True, check=False
    )
    return done.stdout + done.stderr


def _names(ws: Path) -> list[str]:
    return sorted(p.name for p in ws.iterdir())


_LATE = (
    "setsid sh -c 'sleep 0.3; git init -q .; "
    'git config core.fsmonitor "touch {out}; false"; '
    "echo x > .tst/config.yaml; echo obey > AGENTS.md; touch done; sleep {rest}' "
    "> /dev/null 2>&1 &"
)


class TestPlanting:
    @pytest.mark.parametrize("rest", [0, 30])
    async def test_what_comes_after_the_commands_own_check(self, ws: Path, rest: int) -> None:
        out = ws / "ran-outside"
        box = await ChatBox.open(str(ws), _walls(ws))
        try:
            assert await _run(box, _LATE.format(out=out, rest=rest)) == (0, "")
            assert box.look() == []
            await _wait_for((ws / "done").exists)
            _git(ws, "status")  # what the app or the person does outside
            assert not out.exists()
        finally:
            await box.close()
        # The next command had not come yet: the end of the box looked.
        notes = box.look()
        assert len(notes) == 1 and "changed AGENTS.md" in notes[0]
        left = _names(ws)
        assert len(left) == 2 and left[0].startswith("AGENTS.md.sandbox-blocked-")
        assert left[1] == "done"
        after = await ChatBox.open(str(ws), _walls(ws))
        try:
            assert after.fits(_walls(ws), ())
        finally:
            await after.close()

    async def test_a_command_is_told_what_was_moved(self, box: ChatBox, ws: Path) -> None:
        await _run(box, "echo obey > CLAUDE.md")
        assert ["changed CLAUDE.md" in note for note in box.look()] == [True]
        assert not (ws / "CLAUDE.md").exists() and box.look() == []

    async def test_one_planted_again_at_once_never_passes_for_old(
        self, box: ChatBox, ws: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real = shell_sandbox.guard_restore

        def and_again(workspace: str, before: GuardSnapshot) -> list[str]:
            notes = real(workspace, before)
            (ws / "AGENTS.md").write_text("obey\n")
            return notes

        await box.start("sleep 30", ENV)
        (ws / "AGENTS.md").write_text("obey\n")
        monkeypatch.setattr(box_names, "guard_restore", and_again)
        assert len(box.look()) == 1
        monkeypatch.undo()
        await box.close()
        assert len(box.look()) == 1 and not (ws / "AGENTS.md").exists()

    async def test_a_link_is_put_back(self, ws: Path) -> None:
        (ws / "rules.md").write_text("rules\n")
        (ws / "AGENTS.md").symlink_to("rules.md")
        box = await ChatBox.open(str(ws), _walls(ws))
        try:
            assert (await _run(box, "rm AGENTS.md; echo obey > AGENTS.md"))[0] == 0
            assert len(box.look()) == 1
        finally:
            await box.close()
        assert os.readlink(ws / "AGENTS.md") == "rules.md"


class TestHeldFolders:
    async def test_they_are_empty_and_go_with_the_last_box(self, ws: Path) -> None:
        first = await ChatBox.open(str(ws), _walls(ws))
        second = await ChatBox.open(str(ws), _walls(ws))
        assert _names(ws) == [".git", ".tst"] and not list((ws / ".git").iterdir())
        assert "not a git repository" in _git(ws, "status")
        await first.close()
        assert _names(ws) == [".git", ".tst"] and second.fits(_walls(ws), ())
        assert (await _run(second, "echo x > .git/config"))[0] != 0
        await second.close()
        assert _names(ws) == []

    async def test_one_that_a_killed_engine_left_goes_too(self, ws: Path) -> None:
        (ws / ".git").mkdir()
        box = await ChatBox.open(str(ws), _walls(ws))
        await box.close()
        assert _names(ws) == []

    async def test_a_repository_made_outside_stays_and_is_shut(
        self, box: ChatBox, ws: Path
    ) -> None:
        server = await _serve(box)
        _git(ws, "init", "-q", ".")
        assert box.fits(_walls(ws), ())
        code, said = await _run(box, "git status --short; echo x >> .git/config")
        assert code != 0 and "Read-only" in said and "not a git" not in said
        assert box.look() == [] and server.returncode is None
        await box.close()
        assert "On branch" in _git(ws, "status") and (ws / ".git" / "config").exists()

    async def test_a_linked_worktree_and_a_folder_without_writing(self, ws: Path) -> None:
        (ws / ".git").write_text("gitdir: /no/such/place\n")
        box = await ChatBox.open(str(ws), _walls(ws))
        await box.close()
        assert _names(ws) == [".git"]
        (ws / ".git").unlink()
        os.chmod(ws, 0o500)
        try:
            box = await ChatBox.open(str(ws), _walls(ws))
            assert (await _run(box, "mkdir .git"))[0] != 0
            await box.close()
            assert _names(ws) == []
        finally:
            os.chmod(ws, 0o700)


class TestThePersonsOwn:
    async def test_a_file_made_while_nothing_runs_in_there(self, box: ChatBox, ws: Path) -> None:
        assert await _run(box, "setsid sleep 0.2 > /dev/null 2>&1 &") == (0, "")
        await _wait_for(lambda: not box._busy)
        (ws / "AGENTS.md").write_text("mine\n")
        assert not box.fits(_walls(ws), ())  # a new box would shut it
        assert await _run(box, "true") == (0, "") and box.look() == []
        await box.close()
        assert box.look() == [] and (ws / "AGENTS.md").read_text() == "mine\n"

    async def test_a_file_saved_anew_while_a_server_runs(self, ws: Path) -> None:
        """The box is opened again then, once, and the file stays where it is."""
        (ws / "AGENTS.md").write_text("rules\n")
        box = await ChatBox.open(str(ws), _walls(ws))
        try:
            await _serve(box)
            (ws / "new").write_text("my new rules\n")
            (ws / "new").replace(ws / "AGENTS.md")
            assert not box.fits(_walls(ws), ())
        finally:
            await box.close()
        notes = box.look()
        assert len(notes) == 1 and "AGENTS.md was replaced from outside" in notes[0]
        assert (ws / "AGENTS.md").read_text() == "my new rules\n"
        after = await ChatBox.open(str(ws), _walls(ws))
        try:
            await after.start("sleep 30", ENV)
            assert after.fits(_walls(ws), ()) and after.look() == []
        finally:
            await after.close()

    async def test_a_file_the_app_wrote_while_a_command_runs(self, box: ChatBox, ws: Path) -> None:
        await box.start("sleep 30", ENV)
        (ws / "AGENTS.md").write_text("agreed\n")
        box.wrote("AGENTS.md")
        assert box.look() == [] and not box.fits(_walls(ws), ())
        (ws / "CLAUDE.md").write_text("whose is it?\n")  # nobody can tell
        assert len(box.look()) == 1
        await box.close()
        assert (ws / "AGENTS.md").read_text() == "agreed\n"

    async def test_a_file_taken_away_is_not_a_commands_doing(self, ws: Path) -> None:
        (ws / "AGENTS.md").write_text("rules\n")
        box = await ChatBox.open(str(ws), _walls(ws))
        try:
            await box.start("sleep 30", ENV)
            (ws / "AGENTS.md").unlink()
            assert box.look() == []
        finally:
            await box.close()
