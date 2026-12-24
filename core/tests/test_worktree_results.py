"""Closing a chat's own copy never throws a result away (TD-5532).

A flyer in a folder git ignores, a commit on a branch the agent made, and a
commit on no branch at all: each is named before anything is removed, on
every way a copy can go. Installed packages and what was there before the
agent began are no results, so such a copy still closes without a question.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from tests.test_worktree import git, make_repo, on_disk, opened, write_config
from tstd import worktree_results
from tstd.session import Session
from tstd.tools.shell import sanitized_env
from tstd.workspace_trust import TrustStore
from tstd.worktree import SessionWorktree, WorktreeError, changes
from tstd.worktree_results import GIVEN_FILE
from tstd.worktree_session import (
    WorktreeHasChanges,
    close,
    open_child,
    open_worktree,
    settle,
    settle_child,
    start_setup,
)


def put(root: str | Path, rel: str, text: str = "x\n") -> Path:
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def commit(root: str | Path, rel: str, message: str) -> str:
    put(root, rel, f"{message}\n")
    git(Path(root), "add", rel)
    git(Path(root), "commit", "-qm", message)
    return git(Path(root), "rev-parse", "HEAD").strip()


async def question(wt: SessionWorktree) -> str:
    """What closing asks; nothing may be gone by then."""
    with pytest.raises(WorktreeHasChanges) as asked:
        await close(wt, None, title="t")
    assert on_disk(wt.path)
    return str(asked.value)


# ---- the three from the row, and all of them in one copy -------------------


async def test_a_file_git_ignores_is_named_before_anything_is_removed(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    flyer = put(wt.path, "build/flyer.pdf", "flyer\n")

    asked = await question(wt)

    assert "1 file git ignores: build/flyer.pdf" in asked
    assert not await settle(wt)  # a scheduled job's end, and deleting the chat
    assert flyer.read_text(encoding="utf-8") == "flyer\n"


async def test_a_commit_on_the_agents_own_branch_is_named_and_merged(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    git(Path(wt.path), "switch", "-qc", "new-phone")
    commit(wt.path, "phone.txt", "New phone number")

    assert "1 commit on the branch new-phone" in await question(wt)
    assert not await settle(wt)

    # And with an edit on top that is in no commit yet: it goes along.
    put(wt.path, "extra.txt")
    note = await close(wt, "merge", title="t")

    assert "Merged new-phone into the main checkout." in note
    assert on_disk(str(repo / "phone.txt")) and on_disk(str(repo / "extra.txt"))
    assert "New phone number" in git(repo, "log", "--format=%s")
    assert not on_disk(wt.path)
    assert git(repo, "branch", "--list", wt.branch) == ""


async def test_a_commit_on_no_branch_is_named_and_merged(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    git(Path(wt.path), "checkout", "-q", "--detach")
    tip = commit(wt.path, "prices.txt", "New prices")

    asked = await question(wt)
    assert f"1 commit on no branch: {tip[:7]} New prices" in asked
    assert not await settle(wt)

    note = await close(wt, "merge", title="t")
    assert f"up to {tip[:7]}, which were on no branch" in note
    assert (repo / "prices.txt").read_text(encoding="utf-8") == "New prices\n"
    assert not on_disk(wt.path)


@pytest.mark.parametrize("restart", ["reset -q --hard", "checkout -q -B", "switch -q -C"])
async def test_commits_taken_off_the_branch_are_named(tmp_path: Path, restart: str) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    tip = commit(wt.path, "prices.txt", "New prices")
    onto = [wt.base] if restart.startswith("reset") else [wt.branch, wt.base]
    git(Path(wt.path), *restart.split(), *onto)

    assert f"1 commit on no branch: {tip[:7]} New prices" in await question(wt)
    assert not await settle(wt)
    assert on_disk(wt.path)


async def test_a_branch_started_again_beside_other_work_loses_nothing(tmp_path: Path) -> None:
    """The dropped commit is asked about too, and stays findable after the merge."""
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    here = Path(wt.path)
    git(here, "switch", "-qc", "feature")
    dropped = commit(here, "prices.txt", "New prices")
    git(here, "checkout", "-q", "-B", "feature", wt.base)
    commit(here, "phone.txt", "New phone number")

    asked = await question(wt)
    assert "1 commit on the branch feature" in asked
    assert f"1 commit on no branch: {dropped[:7]} New prices" in asked

    await close(wt, "merge", title="t")
    assert on_disk(str(repo / "phone.txt"))
    assert git(repo, "branch", "--contains", dropped) != ""


async def test_commits_made_into_one_are_counted_once(tmp_path: Path) -> None:
    """Squashed, then reworded: the older versions are not work of their own."""
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    here = Path(wt.path)
    commit(here, "a.txt", "One")
    commit(here, "b.txt", "Two")
    git(here, "reset", "-q", "--soft", wt.base)
    git(here, "commit", "-qm", "Both")
    git(here, "commit", "-q", "--amend", "-m", "Both files")

    found = await changes(wt, sanitized_env())
    assert [(line.commits, line.branch) for line in found.lines] == [(1, wt.branch)]


async def test_all_three_in_one_copy_are_named_and_none_is_lost(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    here = Path(wt.path)
    git(here, "switch", "-qc", "new-phone")
    commit(here, "phone.txt", "New phone number")
    git(here, "checkout", "-q", "--detach", wt.base)
    loose = commit(here, "prices.txt", "New prices")
    git(here, "switch", "-q", wt.branch)
    put(here, "build/flyer.pdf", "flyer\n")

    asked = await question(wt)
    assert "1 commit on the branch new-phone" in asked
    assert f"1 commit on no branch: {loose[:7]} New prices" in asked
    assert "1 file git ignores: build/flyer.pdf" in asked

    note = await close(wt, "merge", title="t")

    # What was checked out had no commits: nothing may claim to be merged.
    assert "Merged" not in note
    assert "Copied what git ignores into the project: build/flyer.pdf." in note
    assert (repo / "build" / "flyer.pdf").read_text(encoding="utf-8") == "flyer\n"
    assert "1 commit on the branch new-phone, not merged" in note
    assert f"1 commit on the branch {wt.branch}-2, not merged" in note
    assert git(repo, "rev-parse", f"{wt.branch}-2").strip() == loose
    assert not on_disk(wt.path)


async def test_remove_says_which_branches_of_the_agent_are_left(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    git(Path(wt.path), "switch", "-qc", "new-phone")
    commit(wt.path, "phone.txt", "New phone number")

    note = await close(wt, "remove", title="t")

    assert "Still in the repository: new-phone." in note
    assert not on_disk(wt.path)
    assert "new-phone" in git(repo, "branch", "--list", "new-phone")


# ---- what is no result ------------------------------------------------------


async def test_a_copy_with_only_packages_and_caches_closes_without_a_question(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path / "repo")
    (repo / ".gitignore").write_text(
        "node_modules/\n__pycache__/\n.venv/\nenv-win/\n.pytest_cache/\nvendor/\n.DS_Store\n",
        encoding="utf-8",
    )
    git(repo, "commit", "-qam", "ignore")
    wt = await opened(repo, tmp_path)
    here = Path(wt.path)
    put(here, "node_modules/.package-lock.json")
    put(here, "node_modules/left-pad/dist/index.js")
    put(here, "app/node_modules/x/build/report.pdf")
    (here / "node_modules" / "linked").symlink_to(here / "app")  # pnpm and workspaces link
    put(here, "tools/__pycache__/a.cpython-313.pyc")
    put(here, ".venv/pyvenv.cfg")
    put(here, ".venv/lib/python3/site-packages/a.py")
    put(here, "env-win/pyvenv.cfg")
    put(here, "env-win/.gitignore", "*\n")  # uv and venv write one: git then lists the contents
    put(here, "env-win/Lib/a.py")
    put(here, ".pytest_cache/README.md")
    put(here, ".pytest_cache/v/cache/lastfailed")
    put(here, "vendor/autoload.php")
    put(here, "vendor/composer/installed.json")
    put(here, ".DS_Store")

    note = await close(wt, None, title="t")

    assert "no changes" in note
    assert not on_disk(wt.path)


@pytest.mark.parametrize(
    "rel",
    [
        "node_modules/flyer.pdf",
        ".venv/flyer.pdf",
        "tools/__pycache__/flyer.pdf",
        "dist/app.zip",
        "target/release/app",
        "coverage/index.html",
        "venv/notes.txt",  # called like one, but no virtualenv
        ".env",
    ],
)
async def test_when_it_is_not_sure_it_names_the_file_and_asks(tmp_path: Path, rel: str) -> None:
    repo = make_repo(tmp_path / "repo")
    (repo / ".gitignore").write_text(
        "node_modules/\n__pycache__/\n.venv/\nvenv/\ndist/\ntarget/\ncoverage/\n.env\n",
        encoding="utf-8",
    )
    git(repo, "commit", "-qam", "ignore")
    wt = await opened(repo, tmp_path)
    put(wt.path, "node_modules/left-pad/index.js")
    put(wt.path, ".venv/pyvenv.cfg")
    put(wt.path, rel)

    assert f"1 file git ignores: {rel}" in await question(wt)


async def test_a_folder_that_cannot_be_read_is_not_taken_for_empty(tmp_path: Path) -> None:
    if os.name == "nt" or os.geteuid() == 0:
        pytest.skip("needs a folder this user may not read")
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    put(wt.path, "build/closed/flyer.pdf")
    closed = Path(wt.path) / "build" / "closed"
    closed.chmod(0)
    try:
        assert "build/closed" in await question(wt)
    finally:
        closed.chmod(0o700)


async def test_many_files_in_one_folder_are_one_name_with_their_number(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    for n in range(40):
        put(wt.path, f"build/page-{n}.html")

    assert "40 files git ignores: build/ (40 files)" in await question(wt)


async def test_a_name_that_is_no_text_can_still_be_told(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    (Path(wt.path) / "build").mkdir()
    name = os.fsencode(str(Path(wt.path) / "build")) + b"/fly\xff\ner.pdf"
    try:
        os.close(os.open(name, os.O_CREAT | os.O_WRONLY))
    except OSError:
        pytest.skip("this file system takes only text names")

    asked = await question(wt)
    asked.encode("utf-8")
    assert "build/fly\N{REPLACEMENT CHARACTER}\N{REPLACEMENT CHARACTER}er.pdf" in asked


async def test_copied_in_and_set_up_files_are_no_result_until_they_change(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    put(repo, ".env", "KEY=1\n")
    put(repo, ".tst/worktree-include", ".env\n")
    trust = TrustStore(tmp_path / "trust.json")
    write_config(repo, "worktree:\n  setup: mkdir -p build && echo made > build/lib.js\n")
    from tstd.workspace_trust import read_view

    trust.record(repo, read_view(repo, trust).sha256, "trusted")
    made = await open_worktree(str(repo), "abcd1234", folder=tmp_path / "wts", trust=trust)
    wt = made.worktree
    assert wt is not None
    sess = Session(str(wt.root))
    sess.worktree = wt

    async def on_done(_s: Session) -> None:
        return None

    await start_setup(sess, made.setup, 30.0, on_done)
    assert (Path(wt.path) / "build" / "lib.js").exists()
    # The user's own file has changed since: the old copy is still no result.
    put(repo, ".env", "KEY=2\n")

    assert not (await changes(wt, sanitized_env())).changed

    # The same length, and the old time put back: written is written.
    env_file = Path(wt.path) / ".env"
    before = env_file.stat()
    env_file.write_text("KEY=9\n", encoding="utf-8")
    os.utime(env_file, ns=(before.st_atime_ns, before.st_mtime_ns))
    put(wt.path, "build/lib.js", "rebuilt\n")

    asked = await question(wt)
    assert "2 files git ignores" in asked
    assert ".env" in asked and "build/lib.js" in asked


async def test_a_setup_that_runs_late_does_not_take_the_agents_file_for_its_own(
    tmp_path: Path,
) -> None:
    """Trusting the config mid-chat runs its setup then, after the agent's work."""
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    put(wt.path, "build/flyer.pdf")
    sess = Session(str(wt.root))
    sess.worktree = wt

    async def on_done(_s: Session) -> None:
        return None

    await start_setup(sess, "echo made > build/lib.js", 30.0, on_done)

    assert "build/flyer.pdf" in await question(wt)


async def test_an_older_copy_without_the_record_leaves_out_what_the_project_has(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path / "repo")
    put(repo, ".env", "KEY=1\n")
    put(repo, ".tst/worktree-include", ".env\n")
    wt = await opened(repo, tmp_path)
    git_dir = git(Path(wt.path), "rev-parse", "--absolute-git-dir").strip()
    (Path(git_dir) / GIVEN_FILE).unlink()

    assert not (await changes(wt, sanitized_env())).changed
    put(wt.path, ".env", "KEY=2\n")
    assert ".env" in await question(wt)


# ---- merging back ------------------------------------------------------------


async def test_merge_back_never_writes_over_the_projects_own_file(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    put(repo, "build/index.html", "the project's\n")
    wt = await opened(repo, tmp_path)
    put(wt.path, "feature.txt")
    put(wt.path, "build/index.html", "the agent's\n")
    put(wt.path, "build/new.js")

    note = await close(wt, "merge", title="t")

    assert f"Merged {wt.branch} into the main checkout." in note
    assert (repo / "feature.txt").exists()
    assert (repo / "build" / "index.html").read_text(encoding="utf-8") == "the project's\n"
    # Whole or not at all: no mix of two builds.
    assert not (repo / "build" / "new.js").exists()
    assert f"The folder {wt.path} stays" in note and "build/new.js" in note
    assert (Path(wt.path) / "build" / "index.html").read_text(encoding="utf-8") == "the agent's\n"


async def test_merge_back_keeps_a_copy_when_a_file_cannot_be_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    put(wt.path, "build/flyer.pdf", "flyer\n")

    def full(_src: Path, dst: Path, *, follow_symlinks: bool) -> None:
        Path(dst).write_text("fl", encoding="utf-8")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(worktree_results.shutil, "copy2", full)
    note = await close(wt, "merge", title="t")

    assert "stays" in note and "build/flyer.pdf" in note
    assert not (repo / "build" / "flyer.pdf").exists()
    assert on_disk(f"{wt.path}/build/flyer.pdf")


async def test_a_folder_that_cannot_be_copied_whole_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    for name in ("a.pdf", "deep/b.pdf", "z.pdf"):
        put(wt.path, f"build/{name}", f"{name}\n")
    real, copied = shutil.copy2, []

    def fills_up(src: Path, dst: Path, *, follow_symlinks: bool) -> None:
        if len(copied) == 2:
            raise OSError(28, "No space left on device")
        real(src, dst, follow_symlinks=follow_symlinks)
        copied.append(dst)

    monkeypatch.setattr(worktree_results.shutil, "copy2", fills_up)
    note = await close(wt, "merge", title="t")

    assert len(copied) == 2 and "stays" in note
    assert not (repo / "build").exists()
    assert on_disk(f"{wt.path}/build/a.pdf")


async def test_a_link_in_the_project_does_not_carry_a_result_out_of_it(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    (tmp_path / "elsewhere").mkdir()
    (repo / ".gitignore").write_text("build\n", encoding="utf-8")
    git(repo, "commit", "-qam", "ignore")
    (repo / "build").symlink_to(tmp_path / "elsewhere")
    wt = await opened(repo, tmp_path)
    put(wt.path, "build/flyer.pdf")

    note = await close(wt, "merge", title="t")

    assert "stays" in note
    assert list((tmp_path / "elsewhere").iterdir()) == []


async def test_a_repository_the_agent_made_inside_the_copy_is_kept(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    make_repo(Path(wt.path) / "site")
    put(wt.path, "feature.txt")

    note = await close(wt, "merge", title="t")

    assert "Merged" in note and (repo / "feature.txt").exists()
    assert "stays" in note and "site/" in note
    assert on_disk(f"{wt.path}/site/README.md")


@pytest.mark.parametrize("in_setup", [True, False])
async def test_edits_in_a_submodule_are_named_and_kept(tmp_path: Path, in_setup: bool) -> None:
    """git says nothing about an edit inside a submodule."""
    module = make_repo(tmp_path / "module")
    repo = make_repo(tmp_path / "repo")
    allow = ("-c", "protocol.file.allow=always")
    git(repo, *allow, "submodule", "--quiet", "add", str(module), "module")
    git(repo, "commit", "-qm", "module")
    made = await open_worktree(str(repo), "abcd1234", folder=tmp_path / "wts", trust=None)
    wt = made.worktree
    assert wt is not None
    sess = Session(str(wt.root))
    sess.worktree = wt

    async def on_done(_s: Session) -> None:
        return None

    init = f"git {' '.join(allow)} submodule --quiet update --init"
    await start_setup(sess, init if in_setup else "", 30.0, on_done)
    # Not there, or untouched since the setup: nothing to ask about.
    assert not (await changes(wt, sanitized_env())).changed
    if not in_setup:
        git(Path(wt.path), *allow, "submodule", "--quiet", "update", "--init")
    put(wt.path, "module/README.md", "the agent's\n")

    asked = await question(wt)
    assert "in a repository of its own: module/" in asked and "module/README.md" in asked

    note = await close(wt, "merge", title="t")
    assert "stays" in note and "module/README.md" in note
    assert on_disk(f"{wt.path}/module/README.md")
    assert (repo / "module" / "README.md").read_text(encoding="utf-8") == "hello\n"


async def test_its_own_branch_stays_when_it_has_commits_the_merge_did_not_take(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    commit(wt.path, "first.txt", "On its own branch")
    git(Path(wt.path), "switch", "-qc", "new-phone", wt.base)
    commit(wt.path, "phone.txt", "New phone number")

    asked = await question(wt)
    assert "1 commit on the branch new-phone\n" in asked
    assert f"1 commit on the branch {wt.branch} (not checked out" in asked

    note = await close(wt, "merge", title="t")
    assert "Merged new-phone" in note and f"on the branch {wt.branch}, not merged" in note
    assert (repo / "phone.txt").exists() and not (repo / "first.txt").exists()
    assert "On its own branch" in git(repo, "log", "-1", "--format=%s", wt.branch)


async def test_work_already_in_the_project_is_not_called_merged(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    commit(wt.path, "first.txt", "First")
    git(repo, "merge", "-q", "--ff-only", wt.branch)

    note = await close(wt, "merge", title="t")

    assert "Merged" not in note and "already had the commits" in note
    assert not on_disk(wt.path)


async def test_a_refused_merge_leaves_the_ignored_results_where_they_are(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    put(wt.path, "README.md", "theirs\n")
    put(wt.path, "build/flyer.pdf")
    put(repo, "README.md", "ours\n")
    git(repo, "commit", "-qam", "ours")

    with pytest.raises(WorktreeError, match="conflict"):
        await close(wt, "merge", title="t")

    assert on_disk(f"{wt.path}/build/flyer.pdf")
    assert not (repo / "build").exists()


async def test_a_folder_deleted_by_hand_still_names_its_loose_commit(tmp_path: Path) -> None:
    import shutil

    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    git(Path(wt.path), "checkout", "-q", "--detach")
    tip = commit(wt.path, "prices.txt", "New prices")
    shutil.rmtree(wt.path)

    with pytest.raises(WorktreeHasChanges, match=tip[:7]):
        await close(wt, None, title="t")
    assert "Merged" in await close(wt, "merge", title="t")
    assert (repo / "prices.txt").exists()


# ---- a helper's copy ---------------------------------------------------------


async def child(repo: Path, tmp_path: Path) -> SessionWorktree:
    parent = Session(str(repo))
    parent.worktree_folder = tmp_path / "wts"
    return await open_child(parent, "c" * 32)


async def test_a_helpers_ignored_file_keeps_its_folder_and_is_named(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await child(repo, tmp_path)
    put(wt.path, "build/flyer.pdf", "flyer\n")

    note = await settle_child(wt, "Make a flyer")

    assert "build/flyer.pdf" in note and wt.path in note
    assert "committed on branch" not in note
    assert on_disk(f"{wt.path}/build/flyer.pdf")


@pytest.mark.parametrize("detached", [False, True])
async def test_a_helpers_work_reaches_its_branch_wherever_it_committed(
    tmp_path: Path, detached: bool
) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await child(repo, tmp_path)
    here = Path(wt.path)
    git(here, *(("checkout", "-q", "--detach") if detached else ("switch", "-qc", "new-phone")))
    commit(here, "phone.txt", "New phone number")
    put(here, "extra.txt")

    note = await settle_child(wt, "Change the phone number")

    assert f"committed on branch {wt.branch}, not in your files" in note
    held = git(repo, "ls-tree", "--name-only", wt.branch).split()
    assert "phone.txt" in held and "extra.txt" in held
    assert not on_disk(wt.path)


async def test_a_helpers_two_lines_of_work_are_both_on_a_branch(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await child(repo, tmp_path)
    here = Path(wt.path)
    commit(here, "first.txt", "First")
    git(here, "checkout", "-q", "--detach", wt.base)
    commit(here, "second.txt", "Second")

    note = await settle_child(wt, "Two things")

    assert f"committed on branch {wt.branch}-2" in note
    assert f"Also 1 commit on the branch {wt.branch}, not in {wt.branch}-2" in note
    assert "second.txt" in git(repo, "ls-tree", "--name-only", f"{wt.branch}-2").split()
    assert "first.txt" in git(repo, "ls-tree", "--name-only", wt.branch).split()
