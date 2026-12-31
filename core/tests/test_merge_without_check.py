"""Merge back when the repository's own check lacks something in the copy (TD-5608).

A chat's copy has none of what git ignores. A check that starts a program from
``node_modules`` refused every merge from there, and the person had no way on.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import tstd
from tests.test_artifacts import _open, _shutdown
from tests.test_copies_kept import posix, script
from tests.test_worktree import git, make_repo, on_disk, opened
from tests.test_worktree_daemon import _send, _wt_daemon
from tests.test_worktree_results import put
from tstd.repo_checks import _what_is_missing
from tstd.worktree import WorktreeError
from tstd.worktree_session import WorktreeCheckLacks, close

#: A hook of a project whose linter ``npm install`` puts there.
LINT = "echo looked >> ../looked\nnode_modules/.bin/lint . || exit 1\n"

LACKS = [
    "sh: 1: eslint: not found",
    "/bin/sh: eslint: not found",
    "/bin/sh: line 3: eslint: command not found",
    ".git/hooks/pre-commit: 4: npx: not found",
    "zsh:1: command not found: ruff",
    "node_modules/.bin/lint-staged: No such file or directory",
    "Error: Cannot find module 'typescript'",
    "Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'eslint' imported from /w/eslint.config.js",
    "a.ts(1,19): error TS2307: Cannot find module 'react' or its corresponding declarations.",
    'npm error npx canceled due to missing packages and no YES option: ["lint-staged@16.1.0"]',
    "npm error could not determine executable to run",
    'error Command "lint-staged" not found.',
    ' ERR_PNPM_RECURSIVE_EXEC_FIRST_FAIL  Command "eslint" not found',
    " WARN  Local package.json exists, but node_modules missing, did you mean to install?",
    "Usage Error: The project in /w/package.json doesn't seem to have been installed",
    "ModuleNotFoundError: No module named 'yaml'",
    "/usr/bin/python3: No module named ruff",
    "`pre-commit` not found.  Did you forget to activate your virtualenv?",
    "bundler: command not found: rubocop",
    "Could not find rake-13.2.1 in locally installed gems",
    "make: *** [Makefile:4: lint] Error 127",
    "error: no such command: `nextest`",
    "'eslint' is not recognized as an internal or external command,",
    "The system cannot find the path specified.",
    "Error: ENOENT: no such file or directory, open '.env'",
]
FOUND_FAULT = [
    "keys.txt: a key in it",
    "src/app.ts: trailing whitespace",
    "  12:3  error  'x' is assigned a value but never used  no-unused-vars",
    "FAILED tests/test_user.py::test_get - assert 404 == 200: user not found",
    "1 test failed: page not found",
    "error: the key was not found in the dictionary",
    "Would reformat: app.py",
    "",
]


@pytest.mark.parametrize("line", LACKS)
def test_a_check_that_says_something_is_not_there_is_known_by_it(line: str) -> None:
    assert _what_is_missing(f"checking\n{line}\nhusky - failed\n", 1) == line.strip()


@pytest.mark.parametrize("said", FOUND_FAULT)
def test_a_check_that_found_a_fault_is_not_one_that_lacks_something(said: str) -> None:
    assert _what_is_missing(said, 1) is None


def test_the_code_alone_says_that_a_program_was_not_found() -> None:
    """In whatever language the shell speaks."""
    assert _what_is_missing("eslint: Kommando nicht gefunden.", 127) == ""


async def _with_lint(tmp_path: Path) -> Path:
    """A repository whose check runs a linter that git ignores."""
    repo = make_repo(tmp_path / "repo")
    (repo / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "ignore")
    script(repo / ".git/hooks/pre-commit", LINT)
    script(repo / "node_modules/.bin/lint", "exit 0\n")
    return repo


@posix
async def test_a_person_can_merge_without_a_check_that_lacks_something(tmp_path: Path) -> None:
    repo = await _with_lint(tmp_path)
    wt = await opened(repo, tmp_path)
    looked = Path(wt.path).parent / "looked"
    put(wt.path, "app.py")
    put(wt.path, "notes.txt")
    before = git(repo, "rev-parse", "HEAD")

    with pytest.raises(WorktreeCheckLacks) as refused:
        await close(wt, "merge", title="t")
    said = str(refused.value)
    assert (
        "own check (pre-commit) refused the files:\n" in said and "node_modules/.bin/lint" in said
    )
    assert said.endswith("It seems to need something this copy does not have.")
    assert git(repo, "rev-parse", "HEAD") == before
    assert git(Path(wt.path), "rev-parse", "HEAD") == before
    assert looked.read_text(encoding="utf-8") == "looked\n"

    note = await close(wt, "merge", title="t", files=["app.py"], unchecked=True)
    assert note.startswith("Merged ")
    assert "own check (pre-commit) did not run: you merged without it." in note
    assert on_disk(str(repo / "app.py")) and not on_disk(str(repo / "notes.txt"))
    assert looked.read_text(encoding="utf-8") == "looked\n"  # it did not run again


@posix
async def test_the_line_that_says_what_is_missing_is_told_when_the_end_has_it_not(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path / "repo")
    hook = 'echo "sh: 1: eslint: not found"\nfor i in $(seq 400); do echo "line $i"; done\nexit 1\n'
    script(repo / ".git/hooks/pre-commit", hook)
    wt = await opened(repo, tmp_path)
    put(wt.path, "app.py")
    with pytest.raises(WorktreeCheckLacks, match=r"does not have: sh: 1: eslint: not found$"):
        await close(wt, "merge", title="t")


@posix
async def test_a_check_that_refused_the_files_themselves_offers_no_way_round(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path / "repo")
    script(repo / ".git/hooks/pre-commit", 'echo "app.py: a key in it"\nexit 1\n')
    wt = await opened(repo, tmp_path)
    put(wt.path, "app.py")
    with pytest.raises(WorktreeError) as refused:
        await close(wt, "merge", title="t")
    assert not isinstance(refused.value, WorktreeCheckLacks)
    assert "seems to need" not in str(refused.value)


@posix
async def test_the_window_hears_that_the_check_lacks_something_and_may_skip_it(
    tmp_path: Path,
) -> None:
    repo = await _with_lint(tmp_path)
    daemon = _wt_daemon(tmp_path / "data")
    sid = await _open(daemon, repo)
    try:
        sess = daemon.session_registry.get(sid)
        assert sess is not None and sess.worktree is not None and sess.worktree_ready is not None
        await sess.worktree_ready.wait()
        put(sess.worktree.path, "app.py")
        merge = {"type": "close_worktree", "session_id": sid, "action": "merge"}
        for _ in range(2):  # asked again without the word, it is refused again
            refused = await _send(daemon, merge)
            assert refused["code"] == "worktree_failed" and refused["check_lacks"] is True
            assert not on_disk(str(repo / "app.py"))
        merged = await _send(daemon, {**merge, "skip_check": True})
        assert merged["type"] == "session_list", merged
        assert on_disk(str(repo / "app.py"))
    finally:
        await _shutdown(daemon, sid)


@posix
async def test_another_refusal_does_not_say_that_the_check_lacks_something(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    script(repo / ".git/hooks/pre-commit", 'echo "app.py: a key in it"\nexit 1\n')
    daemon = _wt_daemon(tmp_path / "data")
    sid = await _open(daemon, repo)
    try:
        sess = daemon.session_registry.get(sid)
        assert sess is not None and sess.worktree is not None and sess.worktree_ready is not None
        await sess.worktree_ready.wait()
        put(sess.worktree.path, "app.py")
        merge = {"type": "close_worktree", "session_id": sid, "action": "merge"}
        refused = await _send(daemon, merge)
        assert refused["code"] == "worktree_failed" and "check_lacks" not in refused
    finally:
        await _shutdown(daemon, sid)


def test_only_the_persons_message_merges_without_the_check() -> None:
    """No tool, job or other part of the daemon asks for it: the agent can't press the button."""
    root = Path(tstd.__file__).parent
    asks = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if "skip_check" in path.read_text(encoding="utf-8")
    }
    assert asks == {"protocol.py", "daemon.py"}
    daemon = (root / "daemon.py").read_text(encoding="utf-8")
    assert re.findall(r"\S*skip_check\S*", daemon) == ["unchecked=msg.skip_check"]
    closers = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if re.search(r"\bclose_worktree\(|\bmerge_back\(", path.read_text(encoding="utf-8"))
    }
    assert closers == {"daemon.py", "worktree_close.py", "worktree_session.py"}
