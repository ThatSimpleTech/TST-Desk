"""Closing a chat's own copy: the rarer work that used to go without a word (TD-5581).

Work in a folder that is a virtualenv, a commit in a submodule the setup
filled, an edit git was told not to look at, a plan in ``.tst``, a stash.
And Merge back: with an older git, with the files the person ticked, and
with the repository's own pre-commit check.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests.test_artifacts import _open, _shutdown
from tests.test_worktree import git, make_repo, on_disk, opened
from tests.test_worktree_daemon import _send, _wt_daemon
from tests.test_worktree_results import commit, put, question
from tstd import repo_checks
from tstd.autonomy.ledger import DecisionLedger, LedgerEntry
from tstd.data_writes import settle_data_writes
from tstd.grok_acp import persist_prompt_images
from tstd.memory_store import scaffold_workspace_memory
from tstd.tools.shell import sanitized_env
from tstd.worktree import SessionWorktree, WorktreeError, changes, check_out, note_given
from tstd.worktree_session import WorktreeHasChanges, close, open_worktree, settle

posix = pytest.mark.skipif(sys.platform == "win32", reason="the stand-ins are sh scripts")


def script(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{text}", encoding="utf-8")
    path.chmod(0o755)
    return path


async def with_submodule(tmp_path: Path) -> tuple[SessionWorktree, Path]:
    """A copy whose submodule ``lib`` the setup command filled."""
    repo, sub = make_repo(tmp_path / "repo"), make_repo(tmp_path / "sub")
    allow = ("-c", "protocol.file.allow=always", "submodule")
    git(repo, *allow, "add", "-q", str(sub), "lib")
    git(repo, "commit", "-qm", "sub")
    wt = await opened(repo, tmp_path)
    git(Path(wt.path), *allow, "update", "--init", "-q")
    lib = Path(wt.path) / "lib"
    git(lib, "config", "user.email", "test@example.com")
    git(lib, "config", "user.name", "Test")
    await note_given(wt, sanitized_env())
    return wt, lib


# ---- work that goes with the folder ----------------------------------------


@pytest.mark.parametrize("inner_ignore", [True, False])
async def test_work_in_a_folder_that_is_a_virtualenv_is_named(
    tmp_path: Path, inner_ignore: bool
) -> None:
    repo = make_repo(tmp_path / "repo")
    (repo / ".gitignore").write_text("env/\nresults/\n", encoding="utf-8")
    git(repo, "commit", "-qam", "ignore")
    wt = await opened(repo, tmp_path)
    put(wt.path, "env/pyvenv.cfg", "home = /usr\n")
    if inner_ignore:
        put(wt.path, "env/.gitignore", "*\n")
    for installed in ("bin/python", "lib/python3.12/site-packages/a/b.py", "Scripts/x.exe"):
        put(wt.path, f"env/{installed}")
    put(wt.path, "env/share/man/man1/x.1")
    table = put(wt.path, "env/results/2026/table.csv", "work\n")
    put(wt.path, "env/results/__pycache__/x.pyc")

    assert "1 file git ignores: env/results/2026/table.csv" in await question(wt)
    assert not await settle(wt)
    assert on_disk(str(table))


async def test_a_virtualenv_with_nothing_of_the_persons_closes_without_a_question(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    for made in ("pyvenv.cfg", ".gitignore", "bin/python", "lib/a.py", "etc/jupyter/x.json"):
        put(wt.path, f"env/{made}", "*\n")
    assert "it had no changes" in await close(wt, None, title="t")


async def test_a_commit_in_a_submodule_the_setup_filled_is_named(tmp_path: Path) -> None:
    wt, lib = await with_submodule(tmp_path)
    old = git(lib, "rev-parse", "HEAD").strip()
    commit(lib, "work.txt", "work in lib")
    git(lib, "checkout", "-q", old)

    assert "only this copy has: lib/ (1 commit)" in await question(wt)
    note = await close(wt, "merge", title="t")
    assert "stays: it has the only copy of lib/ (1 commit)" in note
    assert on_disk(wt.path)


async def test_a_submodule_nobody_committed_in_is_no_question(tmp_path: Path) -> None:
    wt, lib = await with_submodule(tmp_path)
    git(lib, "checkout", "-q", "-b", "looked")
    assert "it had no changes" in await close(wt, None, title="t")


async def test_a_pushed_commit_in_a_submodule_is_not_only_here(tmp_path: Path) -> None:
    wt, lib = await with_submodule(tmp_path)
    old = git(lib, "rev-parse", "HEAD").strip()
    git(lib, "switch", "-qc", "topic")
    for name in ("a.txt", "b.txt"):
        commit(lib, name, name)
    git(lib, "push", "-q", "origin", "topic")
    git(lib, "checkout", "-q", old)
    assert "it had no changes" in await close(wt, None, title="t")


@pytest.mark.parametrize("mark", ["--skip-worktree", "--assume-unchanged"])
async def test_an_edit_git_was_told_not_to_look_at_is_named(tmp_path: Path, mark: str) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    git(Path(wt.path), "update-index", mark, "README.md")
    put(wt.path, "README.md", "my edit\n")

    assert "1 file git was told to leave alone: README.md" in await question(wt)
    note = await close(wt, "merge", title="t")

    # It is not committed behind git's back, and not lost either.
    assert "stays: it has the only copy of README.md" in note
    assert (Path(wt.path) / "README.md").read_text(encoding="utf-8") == "my edit\n"
    assert (repo / "README.md").read_text(encoding="utf-8") != "my edit\n"


async def test_a_marked_file_nobody_changed_is_no_question(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    git(Path(wt.path), "update-index", "--skip-worktree", "README.md")
    (Path(wt.path) / "README.md").unlink()  # as a sparse checkout leaves it
    assert "it had no changes" in await close(wt, None, title="t")


async def test_commits_before_a_branch_with_no_past_are_named(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    here = Path(wt.path)
    git(here, "checkout", "-q", "--detach")
    tip = commit(here, "prices.txt", "New prices")
    git(here, "checkout", "-q", "--orphan", "fresh")
    commit(here, "b.txt", "start again")

    asked = await question(wt)
    assert "on the branch fresh" in asked
    assert f"1 commit on no branch: {tip[:7]} New prices" in asked


async def test_what_the_app_did_not_write_in_tst_is_the_persons(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    scaffold_workspace_memory(wt.root)
    for own in ("autonomy/DECISIONS.md", "scratch/a/try.py", "attachments/a/shot.png"):
        put(wt.path, f".tst/{own}")
    put(wt.path, ".tst/config.yaml", "policy: {}\n")
    assert await changed_paths(wt) == []

    put(wt.path, ".tst/plan.md", "a plan\n")
    put(wt.path, ".tst/autonomy/CHARTER.md", "mine\n")
    put(wt.path, ".tst/memory/gotchas.md", "The port is 8080.\n")
    assert await changed_paths(wt) == [
        ".tst/autonomy/CHARTER.md",
        ".tst/memory/gotchas.md",
        ".tst/plan.md",
    ]
    assert not await settle(wt)
    await close(wt, "merge", title="t")
    assert on_disk(str(repo / ".tst/plan.md"))


async def changed_paths(wt: SessionWorktree) -> list[str]:
    return sorted((await changes(wt, sanitized_env())).paths)


async def test_closing_says_that_work_is_in_the_stash_list(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    (repo / "README.md").write_text("in the project\n", encoding="utf-8")
    git(repo, "stash", "-q")  # the person's own, and none of this copy's business
    wt = await opened(repo, tmp_path)
    put(wt.path, "README.md", "my edit\n")
    git(Path(wt.path), "stash", "-q")

    note = await close(wt, None, title="t")

    assert "it had no changes. The project's `git stash list` has 1 entry made in it." in note
    assert git(repo, "stash", "list").count("\n") == 2
    plain = await opened(repo, tmp_path / "again")
    git(repo, "stash", "drop", "-q")
    assert "stash" not in await close(plain, None, title="t")


# ---- the app's own files and the project's commits -------------------------


async def test_the_apps_own_files_stay_out_of_a_commit(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    exclude = repo / ".git" / "info" / "exclude"
    exclude.write_text("*.mine", encoding="utf-8")  # the person's, without a last newline
    package = repo / "packages" / "one"  # a project below the repository's top
    entry = LedgerEntry("B", "run `make deploy`", "asked for", None)
    for _ in range(2):
        await DecisionLedger(package).append(entry)
    persist_prompt_images(str(repo), "chat", [("shot.png", b"png", "image/png")])
    for theirs in ("rules/style.md", "skills/ship/SKILL.md", "config.yaml", "memory/notes.md"):
        put(repo, f".tst/{theirs}")
    put(repo, "a.mine")

    git(repo, "add", "-A")

    staged = git(repo, "diff", "--cached", "--name-only").split()
    assert staged == [
        ".tst/config.yaml",
        ".tst/memory/notes.md",
        ".tst/rules/style.md",
        ".tst/skills/ship/SKILL.md",
    ]
    assert exclude.read_text(encoding="utf-8") == (
        "*.mine\n# TST Desk's own files, no part of the project\n"
        "**/.tst/autonomy/DECISIONS.md\n**/.tst/scratch/\n**/.tst/attachments/\n"
    )


async def test_the_log_of_a_copy_is_left_out_of_it_and_no_question(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    await DecisionLedger(wt.root).append(LedgerEntry("B", "a", "b", None))
    assert git(Path(wt.path), "status", "--porcelain") == ""
    assert "it had no changes" in await close(wt, None, title="t")


async def test_a_log_the_project_tracks_is_tracked_as_before(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    commit(repo, ".tst/autonomy/DECISIONS.md", "keep the log")
    await DecisionLedger(repo).append(LedgerEntry("B", "a", "b", None))
    assert git(repo, "status", "--porcelain").split() == ["M", ".tst/autonomy/DECISIONS.md"]


async def test_an_older_versions_log_is_left_out_once_a_chat_opens(tmp_path: Path) -> None:
    repo, other = make_repo(tmp_path / "repo"), make_repo(tmp_path / "other")
    put(repo, ".tst/autonomy/DECISIONS.md")
    daemon = _wt_daemon(tmp_path / "data")
    for project in (repo, other):
        await _shutdown(daemon, await _open(daemon, project))
    assert "DECISIONS" not in git(repo, "status", "--porcelain", "-uall")
    assert ".tst" not in (other / ".git" / "info" / "exclude").read_text(encoding="utf-8")


@posix
async def test_a_linked_exclude_file_is_not_written_through(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    target = put(tmp_path, "shellrc", "alias a=b\n")
    (repo / ".git" / "info" / "exclude").unlink()
    (repo / ".git" / "info" / "exclude").symlink_to(target)
    await DecisionLedger(repo).append(LedgerEntry("B", "a", "b", None))
    assert target.read_text(encoding="utf-8") == "alias a=b\n"
    await DecisionLedger(tmp_path / "no-repo").append(LedgerEntry("B", "a", "b", None))


# ---- Merge back ------------------------------------------------------------


@posix
@pytest.mark.parametrize("too_new", ["--quiet", "--write-tree"])
async def test_merge_back_works_with_an_older_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, too_new: str
) -> None:
    """Git before 2.50 knows no ``merge-tree --quiet``, before 2.38 no
    ``--write-tree``, and before 2.36 no ``worktree list -z``."""
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    clash = (await open_worktree(str(repo), "second", folder=tmp_path / "wts", trust=None)).worktree
    assert clash is not None
    await check_out(Path(clash.path), sanitized_env())
    commit(wt.path, "README.md", "from the first")
    commit(clash.path, "README.md", "from the second")
    git_path = next(p for d in os.get_exec_path() if (p := Path(d) / "git").exists())
    script(
        tmp_path / "bin" / "git",
        f"""all=" $* "
case "$all" in
*" merge-tree "*" {too_new} "*) echo "error: unknown option" >&2; exit 129;;
*" worktree list "*" -z "*) [ {too_new} = --write-tree ] && exit 129;;
esac
exec {git_path} "$@"
""",
    )
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")

    assert f"Merged {wt.branch} into the main checkout." in await close(wt, "merge", title="t")
    before = git(repo, "rev-parse", "HEAD")
    with pytest.raises(WorktreeError, match="would conflict with the main checkout"):
        await close(clash, "merge", title="t")
    assert git(repo, "rev-parse", "HEAD") == before
    assert git(repo, "status", "--porcelain") == ""
    assert on_disk(clash.path)


async def test_merge_back_commits_the_ticked_files_and_keeps_the_rest(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    put(wt.path, "app.py")
    put(wt.path, "keys.txt", "secret\n")

    note = await close(wt, "merge", title="t", files=["app.py"])

    assert on_disk(str(repo / "app.py")) and not on_disk(str(repo / "keys.txt"))
    assert "keys.txt" not in git(repo, "log", "--all", "--name-only", "--format=")
    assert f"The folder {wt.path} stays: it has the only copy of keys.txt." in note
    assert (Path(wt.path) / "keys.txt").read_text(encoding="utf-8") == "secret\n"


@posix
@pytest.mark.parametrize("where", [".git/hooks", ".githooks"])
async def test_the_repositorys_own_check_may_refuse_and_nothing_is_merged(
    tmp_path: Path, where: str
) -> None:
    repo = make_repo(tmp_path / "repo")
    if where == ".githooks":
        git(repo, "config", "core.hooksPath", ".githooks")
        (repo / ".git/info/exclude").write_text(".githooks\n", encoding="utf-8")
    wt = await opened(repo, tmp_path)
    home = repo if where == ".git/hooks" else Path(wt.path)
    script(
        home / where / "pre-commit",
        'git diff --cached --name-only | grep keys && echo "a key in it" && exit 1\nexit 0\n',
    )
    put(wt.path, "app.py")
    put(wt.path, "keys.txt")
    before = git(repo, "rev-parse", "HEAD")

    with pytest.raises(WorktreeError) as refused:
        await close(wt, "merge", title="t")
    assert "own check (pre-commit) refused the files:\nkeys.txt\na key in it" in str(refused.value)
    assert git(repo, "rev-parse", "HEAD") == before
    assert git(Path(wt.path), "rev-parse", "HEAD") == before
    assert git(Path(wt.path), "diff", "--cached", "--name-only") == ""

    # Without that file it passes.
    assert "Merged" in await close(wt, "merge", title="t", files=["app.py"])
    assert on_disk(str(repo / "app.py"))


@posix
async def test_what_the_check_stages_itself_is_committed(tmp_path: Path) -> None:
    """A formatter in a hook writes the file and stages it again."""
    repo = make_repo(tmp_path / "repo")
    script(repo / ".git/hooks/pre-commit", "echo tidy > app.py && git add app.py\n")
    wt = await opened(repo, tmp_path)
    put(wt.path, "app.py", "untidy\n")
    note = await close(wt, "merge", title="t")
    assert (repo / "app.py").read_text(encoding="utf-8") == "tidy\n"
    assert "stays" not in note and not on_disk(wt.path)


@posix
async def test_a_check_that_hangs_is_stopped_and_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repo_checks, "_TIMEOUT", 0.3)
    repo = make_repo(tmp_path / "repo")
    script(repo / ".git/hooks/pre-commit", "sleep 60\n")
    wt = await opened(repo, tmp_path)
    put(wt.path, "app.py")
    with pytest.raises(WorktreeError, match="did not end"):
        await close(wt, "merge", title="t")
    assert on_disk(wt.path)


#: What pre-commit and many a hand-written hook do: aside, check, and back.
ASIDE = """git diff --binary > "$HOME/patch"
git checkout -q -- .
rm new.txt
sh -c "sleep 60; echo late > $PWD/late.txt"
git apply "$HOME/patch"
"""


async def _cut(tmp_path: Path) -> tuple[Path, SessionWorktree]:
    repo = make_repo(tmp_path / "repo")
    for name in ("app.py", "work.py", "old.py"):
        commit(repo, name, name)
    script(repo / ".git/hooks/pre-commit", ASIDE)
    wt = await opened(repo, tmp_path)
    put(wt.path, "app.py", "ticked\n")
    (Path(wt.path) / "work.py").write_bytes(b"an hour of work\r\n")
    put(wt.path, "new.txt", "new\n")
    (Path(wt.path) / "old.py").unlink()
    return repo, wt


def _as_before(wt: SessionWorktree) -> None:
    folder = Path(wt.path)
    assert (folder / "work.py").read_bytes() == b"an hour of work\r\n"
    assert (folder / "app.py").read_text(encoding="utf-8") == "ticked\n"
    assert (folder / "new.txt").read_text(encoding="utf-8") == "new\n"
    assert not on_disk(str(folder / "old.py"))
    changed = {line[3:] for line in git(folder, "status", "--porcelain").splitlines()}
    assert changed - {".tst/"} == {"app.py", "work.py", "new.txt", "old.py"}


def _running(words: str) -> bytes:
    return subprocess.run(["pgrep", "-f", words], capture_output=True, check=False).stdout


async def _aside(wt: SessionWorktree) -> None:
    while on_disk(str(Path(wt.path) / "new.txt")):  # noqa: ASYNC110 - the hook's work
        await asyncio.sleep(0.02)


@posix
@pytest.mark.parametrize("how", ["quit", "limit"])
async def test_a_check_that_is_cut_leaves_the_files_as_they_were(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """TD-5605: what was left out of the merge had been put aside, and was gone."""
    _repo, wt = await _cut(tmp_path)
    if how == "limit":
        monkeypatch.setattr(repo_checks, "_TIMEOUT", 1.0)
    merge = asyncio.create_task(close(wt, "merge", title="t", files=["app.py"]))
    await asyncio.wait_for(_aside(wt), 30)
    if how == "quit":
        assert _running(f"{wt.path}/late.txt")
    began = time.monotonic()
    if how == "quit":
        merge.cancel()
    with pytest.raises((asyncio.CancelledError, WorktreeError)):
        await merge
    await settle_data_writes()
    assert time.monotonic() - began < 4  # the quit has five seconds for everything
    _as_before(wt)
    assert not _running(f"{wt.path}/late.txt")


@posix
@pytest.mark.parametrize("then", ["ask", "settle"])
async def test_files_aside_when_the_app_was_killed_come_back_with_the_next_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    _repo, wt = await _cut(tmp_path)
    monkeypatch.setattr(repo_checks, "put_back", lambda *_: [])  # nobody was there to do it
    merge = asyncio.create_task(close(wt, "merge", title="t", files=["app.py"]))
    await asyncio.wait_for(_aside(wt), 30)
    merge.cancel()
    with pytest.raises(asyncio.CancelledError):
        await merge
    put(wt.path, "app.py", "written since\n")
    if then == "ask":
        with pytest.raises(WorktreeHasChanges, match="4 changed files"):
            await close(wt, None, title="t")
    else:
        assert await settle(wt) is False
    assert (Path(wt.path) / "app.py").read_text(encoding="utf-8") == "written since\n"
    put(wt.path, "app.py", "ticked\n")
    _as_before(wt)


@posix
async def test_a_check_may_change_the_files_it_was_not_asked_about(tmp_path: Path) -> None:
    """One that ends by itself is right, whatever it did."""
    repo = make_repo(tmp_path / "repo")
    script(repo / ".git/hooks/pre-commit", "echo tidy > notes.txt\n")
    wt = await opened(repo, tmp_path)
    put(wt.path, "app.py")
    put(wt.path, "notes.txt", "untidy\n")
    await close(wt, "merge", title="t", files=["app.py"])
    assert (Path(wt.path) / "notes.txt").read_text(encoding="utf-8") == "tidy\n"


# ---- through the daemon ----------------------------------------------------


async def test_the_question_carries_the_files_and_the_answer_the_ticked_ones(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path / "repo")
    daemon = _wt_daemon(tmp_path / "data")
    sid = await _open(daemon, repo)
    try:
        sess = daemon.session_registry.get(sid)
        assert sess is not None and sess.worktree is not None and sess.worktree_ready is not None
        await sess.worktree_ready.wait()
        for name in ("app.py", "notes ñ.txt"):
            put(sess.worktree.path, name)
        close_it: dict[str, Any] = {"type": "close_worktree", "session_id": sid}
        asked = await _send(daemon, close_it)
        assert asked["code"] == "worktree_has_changes"
        assert sorted(asked["files"]) == ["app.py", "notes ñ.txt"]

        # From a window it runs beside the connection's other messages.
        window = _Window()
        merge = {**close_it, "action": "merge", "files": ["notes ñ.txt"]}
        assert await daemon._dispatch_message(json.dumps(merge), window) is None
        await asyncio.sleep(0)
        busy = await _send(daemon, close_it)
        assert busy["code"] == "worktree_busy"
        await next(t for t in daemon._tasks if t.get_name() == f"merge:{sid[:8]}")
        assert [frame["type"] for frame in window.sent] == ["session_list"]
        assert on_disk(str(repo / "notes ñ.txt")) and not on_disk(str(repo / "app.py"))
        assert sess.worktree is None
    finally:
        await _shutdown(daemon, sid)


@pytest.mark.parametrize(
    "name", ["scripts/train.py", "share/notes.md", "etc/my.conf", "local/data.csv", "bin/go.sh"]
)
async def test_work_beside_what_a_virtualenv_holds_is_named(tmp_path: Path, name: str) -> None:
    """TD-5605: these folders people use too, so a file in one is judged by itself."""
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    packages = "lib/python3.12/site-packages"
    record = "tool/x.py,,\n../../../bin/tool,sha256=a,9\n../../../share/tool/x.csv,sha256=b,9\n"
    made = {
        "pyvenv.cfg": "home = /usr\n",
        ".gitignore": "*\n",
        f"{packages}/tool-1.dist-info/RECORD": record,
        f"{packages}/tool/x.py": "",
        f"{packages}/egg.egg-info/installed-files.txt": "../../../../etc/egg.conf\n",
        "local/lib/python3.12/dist-packages/other.py": "",
        "etc/jupyter/x.json": "",
    }
    installed = ["bin/activate.fish", "bin/python3.12", "bin/pip3", "bin/tool"]
    for path in [*made, *installed, "share/tool/x.csv", "etc/egg.conf"]:
        put(wt.path, f"env/{path}", made.get(path, "x\n"))
    (Path(wt.path) / "env/bin/python").symlink_to("/usr/bin/python3")
    (Path(wt.path) / "env/local/include").symlink_to("../lib")
    work = put(wt.path, f"env/{name}", "an hour of work\n")

    asked = await question(wt)
    assert f"1 file git ignores: env/{name}\n" in asked
    work.unlink()
    assert "it had no changes" in await close(wt, None, title="t")


async def test_a_stash_in_a_submodule_is_named(tmp_path: Path) -> None:
    """TD-5605: its list goes with the copy, unlike the project's own."""
    wt, lib = await with_submodule(tmp_path)
    (lib / "README.md").write_text("an hour of work\n", encoding="utf-8")
    git(lib, "stash", "-q")

    assert "only this copy has: lib/ (1 stash)" in await question(wt)
    assert not await settle(wt)
    note = await close(wt, "merge", title="t")
    assert "stays: it has the only copy of lib/ (1 stash)" in note
    assert on_disk(wt.path)


@pytest.mark.parametrize("back", [True, False])
@pytest.mark.parametrize("to", [("-c", "topic"), ("--detach",)])
async def test_a_stash_made_on_another_branch_is_told_too(
    tmp_path: Path, to: tuple[str, ...], back: bool
) -> None:
    repo = make_repo(tmp_path / "repo")
    wt = await opened(repo, tmp_path)
    copy = Path(wt.path)
    git(copy, "switch", "-q", *to)
    (copy / "README.md").write_text("aside\n", encoding="utf-8")
    git(copy, "stash", "-q")
    if back:
        git(copy, "switch", "-q", wt.branch)
    note = await close(wt, None, title="t")
    assert "it had no changes. The project's `git stash list` has 1 entry made in it." in note


@posix
async def test_a_husky_check_that_is_not_installed_here_is_told_and_no_refusal(
    tmp_path: Path,
) -> None:
    """TD-5605: every merge from a fresh copy was refused, for a file `npm install` makes."""
    repo = make_repo(tmp_path / "repo")
    script(repo / ".husky/pre-commit", '. "$(dirname -- "$0")/_/husky.sh"\n\nexit 1\n')
    (repo / ".gitignore").write_text(".husky/_/\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "husky")
    git(repo, "config", "core.hooksPath", ".husky")

    wt = await opened(repo, tmp_path)
    put(wt.path, "app.py")
    note = await close(wt, "merge", title="t")
    assert "did not run: husky" in note and "npm install" in note
    assert on_disk(str(repo / "app.py"))

    # Where it is installed the check runs, and may refuse.
    other = await opened(repo, tmp_path / "2")
    put(other.path, "b.py")
    script(Path(other.path) / ".husky/_/husky.sh", "")
    with pytest.raises(WorktreeError, match="refused the files"):
        await close(other, "merge", title="t")


async def test_a_file_the_project_has_too_can_be_left_out_after_the_refusal(tmp_path: Path) -> None:
    """TD-5605: it was committed by then, and every later try met it again."""
    repo = make_repo(tmp_path / "repo")
    note = ".tst/memory/gotchas.md"
    put(str(repo), note, "- the project's\n")
    wt = await opened(repo, tmp_path)
    put(wt.path, "app.py")
    put(wt.path, "staged.py")
    git(Path(wt.path), "add", "staged.py")
    put(wt.path, note, "- the chat's\n")
    was = git(Path(wt.path), "status", "--porcelain=v1", "-uall")

    with pytest.raises(WorktreeError, match=r"changes of its own in \.tst/memory/gotchas\.md"):
        await close(wt, "merge", title="t")
    assert git(Path(wt.path), "status", "--porcelain=v1", "-uall") == was
    assert not on_disk(str(repo / "app.py"))

    done = await close(wt, "merge", title="t", files={"app.py", "staged.py"})
    assert done.startswith("Merged") and f"the only copy of {note}" in done
    assert on_disk(str(repo / "app.py")) and on_disk(str(repo / "staged.py"))
    assert (repo / note).read_text(encoding="utf-8") == "- the project's\n"


async def test_a_note_takes_the_place_of_the_apps_own_empty_file(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    note = ".tst/memory/gotchas.md"
    empty = "<!-- What went wrong before. -->\n"
    put(str(repo), note, empty)
    wt = await opened(repo, tmp_path)
    put(wt.path, note, "- port 8080\n")
    assert (await close(wt, "merge", title="t")).startswith("Merged")
    assert (repo / note).read_text(encoding="utf-8") == "- port 8080\n"


@posix
async def test_a_merge_that_runs_counts_as_work_that_a_quit_would_cut(tmp_path: Path) -> None:
    """TD-5605: the app asks before it quits, and an update waits for it."""
    repo = make_repo(tmp_path / "repo")
    script(
        repo / ".git/hooks/pre-commit",
        "for i in $(seq 200); do [ -e go ] && break; sleep 0.1; done; rm -f go\n",
    )
    daemon = _wt_daemon(tmp_path / "data")
    sid = await _open(daemon, repo)
    try:
        sess = daemon.session_registry.get(sid)
        assert sess is not None and sess.worktree is not None and sess.worktree_ready is not None
        await sess.worktree_ready.wait()
        folder = Path(sess.worktree.path)
        put(str(folder), "app.py")
        merge = {"type": "close_worktree", "session_id": sid, "action": "merge"}
        assert await daemon._dispatch_message(json.dumps(merge), _Window()) is None
        await asyncio.sleep(0)
        [row] = (await _send(daemon, {"type": "list_sessions"}))["sessions"]
        assert row["busy"] is True
        assert (await daemon._open_local_turns())[0] == [sid]
        (folder / "go").touch()
        await next(t for t in daemon._tasks if t.get_name() == f"merge:{sid[:8]}")
        [row] = (await _send(daemon, {"type": "list_sessions"}))["sessions"]
        assert row["busy"] is False
        assert (await daemon._open_local_turns())[0] == []
    finally:
        await _shutdown(daemon, sid)


async def test_a_file_whose_name_reads_as_a_secret_can_be_ticked(tmp_path: Path) -> None:
    """TD-5605: the window has the masked name, and gives it back."""
    repo = make_repo(tmp_path / "repo")
    daemon = _wt_daemon(tmp_path / "data")
    sid = await _open(daemon, repo)
    names = ["app.py", "secret=aB3dE5fG7hJ9.csv", "secret=kL2mN4pQ6rS8.csv"]
    try:
        sess = daemon.session_registry.get(sid)
        assert sess is not None and sess.worktree is not None and sess.worktree_ready is not None
        await sess.worktree_ready.wait()
        for name in names:
            put(sess.worktree.path, name)
        close_it: dict[str, Any] = {"type": "close_worktree", "session_id": sid}
        asked = (await _send(daemon, close_it))["files"]
        assert asked == ["app.py", "secret=[REDACTED]", "secret=[REDACTED] (2)"]
        # The second of the two that look alike stays out, and only that one.
        window = _Window()
        merge = {**close_it, "action": "merge", "files": asked[:2]}
        assert await daemon._dispatch_message(json.dumps(merge), window) is None
        await next(t for t in daemon._tasks if t.get_name() == f"merge:{sid[:8]}")
        assert [on_disk(str(repo / name)) for name in names] == [True, True, False]
    finally:
        await _shutdown(daemon, sid)


class _Window:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))
