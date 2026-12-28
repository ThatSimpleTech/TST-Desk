"""TD-5503: a command gets no input, and the tool says how commands run.

A command used to share the engine's own input. Started from a terminal or by
the app, that input stays open and silent, so ``read x`` or a "Proceed? [y/N]"
sat there until the timeout.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.test_dod import _arm_autonomy_shell
from tests.test_shell_sandbox import needs_bwrap
from tstd import shell_sandbox
from tstd.boundary_config import BoundaryConfig
from tstd.host_shell import host_shell
from tstd.session import Session
from tstd.shell_sandbox import SandboxSection
from tstd.tools import create_registry, run_shell

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")

ASK = "read x; echo answered=$? got=[$x]"


@pytest.fixture(autouse=True)
def open_engine_input() -> Iterator[None]:
    """Give this process an input that stays open and never says anything."""
    saved = os.dup(0)
    read_end, write_end = os.pipe()
    os.dup2(read_end, 0)
    try:
        yield
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_end, write_end):
            os.close(fd)


@pytest.fixture
def session(tmp_path: Path) -> Session:
    ws = tmp_path.resolve() / "ws"
    ws.mkdir()
    return Session(str(ws))


async def _answers_at_once(session: Session) -> str:
    started = time.monotonic()
    output = await run_shell(session, ASK, timeout_secs=5)
    assert time.monotonic() - started < 1
    assert "answered=1 got=[]" in output
    return output


async def test_a_question_gets_no_answer_at_once(session: Session) -> None:
    await _answers_at_once(session)


async def test_in_the_background(session: Session) -> None:
    await run_shell(session, ASK, background=True)
    job = session.shell_jobs.get("job-1")
    assert job is not None and job.watcher is not None
    await asyncio.wait_for(asyncio.shield(job.watcher), timeout=1)
    assert "answered=1 got=[]" in job.output.read()[0]


@needs_bwrap
async def test_in_the_sandbox(session: Session) -> None:
    session.boundary_config = BoundaryConfig(sandbox=SandboxSection(enabled=True))
    assert shell_sandbox.note() in await _answers_at_once(session)


async def test_in_an_unattended_runs_container(
    session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _arm_autonomy_shell(session, tmp_path, monkeypatch)
    session.autonomy = True
    await _answers_at_once(session)


def _shell_text() -> str:
    tool = create_registry().get("shell")
    assert tool is not None
    return tool.description


async def test_the_tool_says_how_a_command_runs(session: Session) -> None:
    text = _shell_text()
    assert "no input" in text
    assert f"The shell is {host_shell()}" in text
    assert "fresh" in text and "workspace directory" in text
    # What it says is what happens.
    await run_shell(session, "mkdir sub; cd sub; export KEPT=yes")
    output = await run_shell(session, "echo $0 $(pwd) [$KEPT]")
    assert f"{host_shell()} {session.workspace_path} []" in output


@pytest.mark.skipif(not shutil.which("bash"), reason="no bash on this computer")
async def test_a_command_runs_in_bash_where_it_is_installed(session: Session) -> None:
    """Models write bash; under dash each of these lines was an error (TD-5579)."""
    for command, answer in (
        ("[[ abc == a* ]] && echo matched", "matched"),
        ("parts=(one two); echo ${parts[1]}", "two"),
        ("set -o pipefail; false | true; echo ended $?", "ended 1"),
        ("echo 'x=5' > vars; source ./vars; echo got $x", "got 5"),
        ("shopt -q login_shell || echo no login", "no login"),
    ):
        assert answer in await run_shell(session, command), command


async def test_without_bash_it_is_sh_and_the_tool_says_so(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    host_shell.cache_clear()
    monkeypatch.setattr(shutil, "which", lambda *_args, **_kwargs: None)
    try:
        assert host_shell() == "/bin/sh"
        assert "The shell is /bin/sh, not bash" in _shell_text()
        assert "/bin/sh" in await run_shell(session, "echo $0")
    finally:
        host_shell.cache_clear()


def test_on_windows_it_names_cmd(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert "cmd /c" in _shell_text()
