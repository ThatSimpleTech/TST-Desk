"""The path a screenshot reports is one the model's own tools can open (TD-5493).

The saved picture is in the session's folder in the data dir, outside the
workspace wall, so ``fs_read`` refused the path the tools used to report.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_desktop_tools import _dispatcher, _Session
from tstd.browser import MockBrowserDriver
from tstd.desktop import MockDesktopDriver
from tstd.protocol import ScreenFrame
from tstd.tools import ToolDispatcher
from tstd.tools.handlers import register_builtin_handlers

SHOTS = ["desktop_screenshot", "browser_screenshot"]


def _setup(tmp_path: Path) -> tuple[ToolDispatcher, _Session, Path]:
    """A workspace, and a session folder outside it as the data dir is."""
    workspace = (tmp_path / "ws").resolve()
    workspace.mkdir()
    dispatcher, _ = _dispatcher(workspace, MockDesktopDriver())
    register_builtin_handlers(
        dispatcher, desktop_driver=MockDesktopDriver(), browser_driver=MockBrowserDriver()
    )
    session = _Session(tmp_path / "data" / "sess")
    session.persist_dir.mkdir(parents=True)
    session.scratch_path = workspace / ".tst" / "scratch" / session.id
    return dispatcher, session, workspace


@pytest.mark.parametrize("tool", SHOTS)
async def test_fs_read_opens_the_path_a_screenshot_reports(
    tmp_path: Path, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    dispatcher, session, workspace = _setup(tmp_path)
    monkeypatch.setattr(session, "tool_vision", True, raising=False)
    shot = await dispatcher.dispatch("c1", tool, {}, session=session)
    path = json.loads(shot.output)["path"]
    read = await dispatcher.dispatch("c2", "fs_read", {"path": path}, session=session)
    assert read.status == "success", read.output
    assert "was not opened" not in read.output
    (frame,) = [e for e in session.event_log.events if isinstance(e, ScreenFrame)]
    copy = (workspace / path).read_bytes()
    assert copy.startswith(b"\x89PNG")
    # The window's own copy is untouched, and git never sees the model's.
    assert copy == (session.persist_dir / frame.path).read_bytes()
    assert (workspace / ".tst" / "scratch" / ".gitignore").read_text().endswith("*\n")


@pytest.mark.parametrize("tool", SHOTS)
async def test_no_path_is_reported_when_the_copy_cannot_be_made(tmp_path: Path, tool: str) -> None:
    dispatcher, session, workspace = _setup(tmp_path)
    (workspace / ".tst").write_text("a file where the folder would go", encoding="utf-8")
    shot = await dispatcher.dispatch("c1", tool, {}, session=session)
    assert shot.status == "success"
    body = json.loads(shot.output)
    assert "path" not in body
    assert body["width"] == 1
    assert len([e for e in session.event_log.events if isinstance(e, ScreenFrame)]) == 1
