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
from tstd.autonomy.checkpoint import (
    DIRTY_BASELINE,
    GIT_ERROR,
    DecisionClass,
    Notice,
    session_branch,
)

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


# ── The one-time notice about the person's own changes (TD-5573) ─────────


async def test_a_skipped_write_leaves_the_notice_for_the_first_real_one(tmp_path: Path) -> None:
    repo = _ignoring_repo(tmp_path)
    (repo / "a.txt").write_text("the person's edit\n")
    (repo / "run").mkdir()
    (repo / "run" / "shot.mjs").write_text("x\n")
    (repo / "b.txt").write_text("the agent's\n")
    cp = make_checkpointer(repo)

    skipped = [await _checkpoint_file(cp, repo / "run" / "shot.mjs") for _ in range(2)]
    first = await _checkpoint_file(cp, repo / "b.txt")
    second = await _checkpoint_file(cp, repo / "b.txt")

    assert [(o.status, o.notice) for o in skipped] == [("skipped", None)] * 2
    assert first.status == "committed"
    assert first.notice is not None and first.notice.code == DIRTY_BASELINE
    assert second.notice is None


async def test_a_failed_checkpoint_leaves_the_notice_for_the_next(tmp_path: Path) -> None:
    repo = _ignoring_repo(tmp_path)
    (repo / "a.txt").write_text("the person's edit\n")
    (repo / "b.txt").write_text("the agent's\n")
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("not in the repo\n")
    cp = make_checkpointer(repo)

    failed = await _checkpoint_file(cp, outside)
    committed = await _checkpoint_file(cp, repo / "b.txt")

    assert failed.notice is not None and failed.notice.code == GIT_ERROR
    assert committed.notice is not None and committed.notice.code == DIRTY_BASELINE


async def test_a_checkpoint_stands_when_git_cannot_say_what_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _ignoring_repo(tmp_path)
    (repo / "a.txt").write_text("the person's edit\n")
    (repo / "b.txt").write_text("the agent's\n")
    cp = make_checkpointer(repo)
    real = cp._git

    async def slow_status(*args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        if "status" in args:
            raise TimeoutError("git status")
        return await real(*args, env=env)

    with monkeypatch.context() as patched:
        patched.setattr(cp, "_git", slow_status)
        first = await _checkpoint_file(cp, repo / "b.txt")
    (repo / "b.txt").write_text("more\n")
    second = await _checkpoint_file(cp, repo / "b.txt")

    assert (first.status, first.notice) == ("committed", None)
    assert second.notice is not None and second.notice.code == DIRTY_BASELINE
