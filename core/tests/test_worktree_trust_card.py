"""A chat with its own copy asks about the project's files once they are there (TD-5529).

The copy is checked out in the background. The engine looked for the project's
instructions before that, found none, and kept that answer: the window never
asked, and the first replies did not say what they went without.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import eventually
from tests.test_artifacts import _open, _shutdown
from tests.test_worktree import git, make_repo
from tests.test_worktree_config import _live, _wt_daemon
from tstd import folder_trust, worktree_session
from tstd.protocol import BoundaryUpdate
from tstd.session import Session

pytestmark = pytest.mark.folder_trust


def _repo(tmp_path: Path) -> Path:
    repo = make_repo(tmp_path / "repo")
    (repo / "AGENTS.md").write_text("Be brief.\n", encoding="utf-8")
    git(repo, "add", "AGENTS.md")
    git(repo, "commit", "-q", "-m", "instructions")
    return repo


def _hold_checkout(monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    """The checkout waits for the returned event, as a large project's does."""
    go = asyncio.Event()
    check_out = worktree_session.check_out

    async def _held(*args: Any, **kwargs: Any) -> None:
        await go.wait()
        await check_out(*args, **kwargs)

    monkeypatch.setattr(worktree_session, "check_out", _held)
    return go


def _walls(sess: Session) -> list[BoundaryUpdate]:
    return [e for e in sess.event_log.all_events if isinstance(e, BoundaryUpdate)]


async def test_the_question_comes_when_the_files_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    go = _hold_checkout(monkeypatch)
    daemon = _wt_daemon(tmp_path / "data")
    sid = await _open(daemon, _repo(tmp_path))
    try:
        sess = _live(daemon, sid)
        assert sess.worktree is not None and not sess.worktree.filled
        assert [w.folder_trust for w in _walls(sess)] == [None]
        go.set()
        await sess.wait_for_worktree_files()
        # The first turn starts here, seconds after the look that found nothing.
        assert folder_trust.not_loaded(sess.workspace_path) == "AGENTS.md"
        await eventually(lambda: len(_walls(sess)) == 2)
        asked = _walls(sess)[-1].folder_trust
        assert asked is not None and asked.state == "pending"
        assert [f.path for f in asked.files] == ["AGENTS.md"]
    finally:
        go.set()
        await _shutdown(daemon, sid)


async def test_a_trusted_project_is_not_announced_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    go = _hold_checkout(monkeypatch)
    daemon = _wt_daemon(tmp_path / "data")
    repo = _repo(tmp_path)
    daemon.folder_trust.decide(repo, True)
    sid = await _open(daemon, repo)
    try:
        sess = _live(daemon, sid)
        go.set()
        await sess.wait_for_worktree_files()
        await eventually(lambda: sess.worktree_ready is not None and sess.worktree_ready.is_set())
        assert [w.folder_trust for w in _walls(sess)] == [None]
        assert folder_trust.not_loaded(sess.workspace_path) is None
    finally:
        go.set()
        await _shutdown(daemon, sid)
