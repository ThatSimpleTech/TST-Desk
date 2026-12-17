"""Checkpoints leave git-ignored paths out quietly (TD-5463).

The checkpoint design keeps ignored paths out of the undo stack on purpose,
but the refusal went through the error path: every write of a helper script
under an ignored folder logged "checkpoint failed" and told the chat
"Checkpoint failed: ...". A planned skip is not a failure.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from tests.test_checkpoint import _checkpoint_file, _git, _tree_files, make_checkpointer, make_repo
from tstd.autonomy.checkpoint import DIRTY_BASELINE, DecisionClass, Notice, session_branch

_BRANCH = session_branch("test-session")


def _ignoring_repo(tmp_path: Path) -> Path:
    """A repo whose committed ``.gitignore`` ignores ``run/``."""
    repo = make_repo(tmp_path)
    (repo / ".gitignore").write_text("run/\n*.log\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "ignore run/")
    return repo


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def _no_failure(notice: Notice | None) -> bool:
    """Only the one-time note about the user's own changes may ride along."""
    return notice is None or notice.code == DIRTY_BASELINE


def _branch_tip(repo: Path) -> str | None:
    out = _git(repo, "for-each-ref", "--format=%(objectname)", f"refs/heads/{_BRANCH}")
    return out or None


async def test_a_write_of_only_ignored_paths_is_skipped_quietly(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repo = _ignoring_repo(tmp_path)
    (repo / "run").mkdir()
    (repo / "run" / "shot.mjs").write_text("console.log(1)\n")
    cp = make_checkpointer(repo)

    with caplog.at_level(logging.DEBUG, logger="tstd.checkpoint"):
        outcome = await _checkpoint_file(cp, repo / "run" / "shot.mjs")

    assert outcome.status == "skipped"
    assert outcome.notice is None
    assert outcome.commit is None
    assert _warnings(caplog) == []
    assert _branch_tip(repo) is None


async def test_a_mixed_write_commits_the_rest(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repo = _ignoring_repo(tmp_path)
    (repo / "run").mkdir()
    (repo / "run" / "probe.html").write_text("<p>probe</p>\n")
    (repo / "b.txt").write_text("kept\n")
    cp = make_checkpointer(repo)

    with caplog.at_level(logging.DEBUG, logger="tstd.checkpoint"):
        outcome = await cp.checkpoint(
            [repo / "run" / "probe.html", repo / "b.txt"],
            tool_name="fs_write",
            tool_call_id="tc-1",
            decision_class=DecisionClass.A,
            decision_rule="workspace-write",
        )

    assert outcome.status == "committed"
    assert _no_failure(outcome.notice)
    files = _tree_files(repo, outcome.commit or "")
    assert files["b.txt"] == "kept\n"
    assert "run/probe.html" not in files
    assert _warnings(caplog) == []


async def test_a_tracked_file_a_pattern_matches_still_commits(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / "build.log").write_text("first\n")
    _git(repo, "add", "build.log")
    _git(repo, "commit", "-m", "track the log")
    (repo / ".gitignore").write_text("*.log\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "ignore logs")
    (repo / "build.log").write_text("second\n")
    cp = make_checkpointer(repo)

    outcome = await _checkpoint_file(cp, repo / "build.log")

    assert outcome.status == "committed"
    assert _tree_files(repo, outcome.commit or "")["build.log"] == "second\n"


async def test_a_pre_image_of_an_ignored_file_is_silent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repo = _ignoring_repo(tmp_path)
    (repo / "run").mkdir()
    (repo / "run" / "shot.mjs").write_text("old\n")
    cp = make_checkpointer(repo)

    with caplog.at_level(logging.DEBUG, logger="tstd.checkpoint"):
        await cp.preimage([repo / "run" / "shot.mjs"], tool_name="fs_write", tool_call_id="tc-1")

    assert _warnings(caplog) == []
    assert _branch_tip(repo) is None


async def test_a_later_real_write_still_commits(tmp_path: Path) -> None:
    repo = _ignoring_repo(tmp_path)
    (repo / "run").mkdir()
    (repo / "run" / "debug.mjs").write_text("x\n")
    cp = make_checkpointer(repo)
    assert (await _checkpoint_file(cp, repo / "run" / "debug.mjs")).status == "skipped"

    (repo / "c.txt").write_text("real\n")
    outcome = await _checkpoint_file(cp, repo / "c.txt")

    assert outcome.status == "committed"
    assert _no_failure(outcome.notice)
    assert _tree_files(repo, outcome.commit or "")["c.txt"] == "real\n"


async def test_a_real_git_failure_is_still_an_error(tmp_path: Path) -> None:
    repo = _ignoring_repo(tmp_path)
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("not in the repo\n")
    cp = make_checkpointer(repo)

    outcome = await _checkpoint_file(cp, outside)

    assert outcome.status == "error"
    assert outcome.notice is not None
    assert "Checkpoint failed" in outcome.notice.message
