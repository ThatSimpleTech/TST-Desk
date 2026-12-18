"""Each chat's scratch folder for throwaway files (TD-5479).

A model that wrote a test script to ``/tmp`` was refused by the workspace
wall. The chat now has ``.tst/scratch/<chat id>/`` inside its workspace:
the system prompt names it in one line, the file tools and the shell write
there, git does not see it, and a write refused in a temp folder names it.
The wall itself does not move.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from tests.test_dispatch import attach_auto_approver, make_classifier
from tests.test_loop import _fs_dispatcher, make_config, mock_factory, wait_for_turn
from tstd import scratch
from tstd.autonomy import Boundary
from tstd.context import PromptAssembler
from tstd.loop import agent_loop
from tstd.mock import MockProvider, Script
from tstd.provider import content_as_text
from tstd.router import TierRouter
from tstd.session import Session, SessionRunner
from tstd.shell_sandbox import SandboxSection, build_plan
from tstd.tools import ToolDispatcher, create_registry, register_builtin_handlers, run_shell
from tstd.tools.boundary import PathGuard


def _dispatcher(ws: Path) -> ToolDispatcher:
    dispatcher = attach_auto_approver(
        ToolDispatcher(
            create_registry(),
            classifier=make_classifier(str(ws)),
            path_guard=PathGuard(Boundary(workspace_root=ws.resolve())),
            workspace=ws,
        )
    )
    register_builtin_handlers(dispatcher)
    return dispatcher


def _workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


class TestFolder:
    def test_made_with_an_ignore_file_and_kept(self, tmp_path: Path) -> None:
        ws = _workspace(tmp_path)
        folder = scratch.scratch_dir(ws, "chat-1")
        assert folder == ws.resolve() / ".tst" / "scratch" / "chat-1"
        assert scratch.ensure_scratch(folder)
        (folder / "notes.txt").write_text("keep me\n", encoding="utf-8")
        assert scratch.ensure_scratch(folder)
        assert (folder / "notes.txt").read_text(encoding="utf-8") == "keep me\n"
        ignore = folder.parent / ".gitignore"
        assert ignore.read_text(encoding="utf-8").splitlines()[-1] == "*"

    def test_never_recreates_a_missing_workspace(self, tmp_path: Path) -> None:
        folder = scratch.scratch_dir(tmp_path / "moved-away", "chat-1")
        assert not scratch.ensure_scratch(folder)
        assert not (tmp_path / "moved-away").exists()

    @pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
    def test_git_status_does_not_see_it(self, tmp_path: Path) -> None:
        ws = _workspace(tmp_path)
        subprocess.run(["git", "init", "-q", str(ws)], check=True)
        folder = scratch.scratch_dir(ws, "chat-1")
        assert scratch.ensure_scratch(folder)
        (folder / "trip-split-test.cjs").write_text("console.log(1)\n", encoding="utf-8")
        (ws / "real.txt").write_text("work\n", encoding="utf-8")
        status = subprocess.run(
            ["git", "-C", str(ws), "status", "--porcelain", "--untracked-files=all"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert "real.txt" in status
        assert ".tst" not in status

    def test_a_worker_uses_its_chats_folder(self, tmp_path: Path) -> None:
        ws = _workspace(tmp_path)
        parent = Session(str(ws))
        child = Session(str(ws))
        child.parent_id = parent.id
        assert parent.scratch_path == scratch.scratch_dir(ws, parent.id)
        assert child.scratch_path == parent.scratch_path


class TestPrompt:
    def test_one_line_names_the_folder_after_the_shared_prefix(self, tmp_path: Path) -> None:
        ws = _workspace(tmp_path)
        home = tmp_path / "home"
        plain = PromptAssembler(ws, home_dir=home).assemble_sync("brain")
        named = PromptAssembler(ws, home_dir=home, scratch_id="chat-1").assemble_sync("brain")
        line = scratch.prompt_line(scratch.scratch_dir(ws, "chat-1"))
        assert "\n" not in line
        assert "throwaway files" in line
        assert line in named.text
        assert line not in plain.text
        # Chats in one workspace still share the cached prefix.
        assert named.prefix_hash == plain.prefix_hash

    def test_a_worker_in_its_own_worktree_is_told_its_own_copy(self, tmp_path: Path) -> None:
        ws = _workspace(tmp_path)
        tree = tmp_path / "tree"
        tree.mkdir()
        twin = PromptAssembler(ws, home_dir=tmp_path / "home", scratch_id="chat-1").for_workspace(
            tree
        )
        text = twin.assemble_sync("worker").text
        assert scratch.prompt_line(scratch.scratch_dir(tree, "chat-1")) in text


class TestRefusalHint:
    async def test_write_to_tmp_is_refused_and_names_the_folder(self, tmp_path: Path) -> None:
        ws = _workspace(tmp_path)
        session = Session(str(ws))
        target = f"/tmp/splitter-test-{uuid.uuid4().hex}.js"
        result = await _dispatcher(ws).dispatch(
            "w1", "fs_write", {"path": target, "content": "1\n"}, session
        )
        assert result.status == "error"
        assert result.error_code == "boundary_refusal"
        assert "path outside the workspace" in result.output
        assert session.scratch_path.as_posix() in result.output
        assert not await asyncio.to_thread(os.path.lexists, target)

    async def test_other_outside_paths_get_no_hint(self, tmp_path: Path) -> None:
        ws = _workspace(tmp_path)
        session = Session(str(ws))
        # Not Path.home(): the suite's home is a temp folder.
        target = Path("/tst-no-such-root") / uuid.uuid4().hex / "x.js"
        result = await _dispatcher(ws).dispatch(
            "w2", "fs_write", {"path": str(target), "content": "1\n"}, session
        )
        assert result.error_code == "boundary_refusal"
        assert "scratch" not in result.output

    async def test_write_into_the_folder_goes_through(self, tmp_path: Path) -> None:
        ws = _workspace(tmp_path)
        session = Session(str(ws))
        target = session.scratch_path / "trip-split-test.cjs"
        result = await _dispatcher(ws).dispatch(
            "w3", "fs_write", {"path": str(target), "content": "1\n"}, session
        )
        assert result.status == "success", result.output
        assert target.read_text(encoding="utf-8") == "1\n"

    def test_temp_folders(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TMPDIR", str(tmp_path / "tmpdir"))
        assert scratch.is_temp_path(Path("/tmp/a.js"))
        assert scratch.is_temp_path(Path("/private/tmp/a.js"))
        assert scratch.is_temp_path(tmp_path / "tmpdir" / "a.js")
        assert not scratch.is_temp_path(Path("/tst-no-such-root/project/a.js"))


class TestShell:
    async def test_shell_can_write_there_even_after_it_was_removed(self, tmp_path: Path) -> None:
        ws = _workspace(tmp_path)
        session = Session(str(ws))
        shutil.rmtree(ws / ".tst", ignore_errors=True)
        rel = session.scratch_path.relative_to(ws.resolve()).as_posix()
        out = await run_shell(session, f"echo hi > {rel}/probe.txt && echo WROTE")
        assert "WROTE" in out
        assert (session.scratch_path / "probe.txt").read_text() == "hi\n"

    def test_sandbox_binds_the_folder_writable_after_the_tst_pin(self, tmp_path: Path) -> None:
        ws = _workspace(tmp_path)
        folder = scratch.scratch_dir(ws, "chat-1")
        assert scratch.ensure_scratch(folder)
        argv = build_plan(
            str(ws), "true", SandboxSection(enabled=True), home=tmp_path / "h", writable=[folder]
        ).argv

        def at(*run: str) -> int:
            return next(i for i in range(len(argv)) if tuple(argv[i : i + len(run)]) == run)

        tst = str(ws.resolve() / ".tst")
        assert at("--ro-bind", tst, tst) < at("--bind", str(folder), str(folder))

    def test_sandbox_never_binds_a_symlinked_or_outside_folder(self, tmp_path: Path) -> None:
        ws = _workspace(tmp_path)
        (ws / ".git").mkdir()
        (ws / ".tst" / "scratch").mkdir(parents=True)
        planted = ws / ".tst" / "scratch" / "chat-1"
        planted.symlink_to(ws / ".git")
        elsewhere = ws / "src"
        elsewhere.mkdir()
        argv = build_plan(
            str(ws),
            "true",
            SandboxSection(enabled=True),
            home=tmp_path / "h",
            writable=[planted, elsewhere, ws / ".tst"],
        ).argv
        binds = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--bind"]
        assert binds == [str(ws.resolve())]


async def test_a_turn_names_the_folder_and_a_refused_tmp_write_points_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end through the loop: the benchmark's /tmp test script, retried in scratch."""
    ws = _workspace(tmp_path)
    monkeypatch.chdir(ws)
    session = Session(str(ws))
    tmp_target = f"/tmp/trip-split-test-{uuid.uuid4().hex}.cjs"
    in_scratch = session.scratch_path / "trip-split-test.cjs"

    def write(path: str) -> Script:
        return Script(
            kind="tool_call",
            tool_name="fs_write",
            tool_arguments=json.dumps({"path": path, "content": "console.log(1)\n"}),
        )

    mock = MockProvider(
        sequences={
            "test-brain": [
                write(tmp_target),
                write(str(in_scratch)),
                Script(kind="stream", content="done"),
            ]
        }
    )
    registry, dispatcher = _fs_dispatcher(ws)
    runner = SessionRunner(
        session,
        loop_factory=lambda s: agent_loop(
            s,
            TierRouter(lead_turns=50),
            mock_factory(mock),
            make_config(),
            tool_registry=registry,
            tool_dispatcher=dispatcher,
        ),
    )
    await runner.start()
    try:
        await session.add_user_message("write a quick test script")
        await wait_for_turn(session, 1)
    finally:
        await runner.cancel()
    calls = [c for c in mock.calls if c.model == "test-brain"]
    system = content_as_text(calls[0].messages[0].content)
    assert scratch.prompt_line(session.scratch_path) in system
    refusal = content_as_text(calls[1].messages[-1].content)
    assert "Refused: path outside the workspace" in refusal
    assert session.scratch_path.as_posix() in refusal
    assert in_scratch.read_text(encoding="utf-8") == "console.log(1)\n"
    assert (session.scratch_path.parent / ".gitignore").exists()
    assert not await asyncio.to_thread(os.path.lexists, tmp_target)
