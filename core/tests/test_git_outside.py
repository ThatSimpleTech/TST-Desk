"""Git that runs outside the closed-off space, in a project where one was open (TD-5592).

A program in the space can put a link where git writes, after every look at it. So git outside
has walls of its own: it can change the project, and what a link leads to stays as it is.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.test_chat_box import ENV
from tests.test_closed_space_git import GIT, away, doing, git, opened, project
from tests.test_shell_sandbox import needs_bwrap
from tstd.git_safe import git_command
from tstd.sandbox import git_outside
from tstd.sandbox.box_names import Names

__all__ = ["away", "project"]  # fixtures of the neighbour
pytestmark = needs_bwrap

Done = subprocess.CompletedProcess[str]
Git = Callable[..., Done]
MINE = "# mine\n"


@pytest.fixture
def home(away: Path) -> Path:
    """The person's home: a start file of the shell, and a key."""
    folder = away / "home"
    (folder / ".ssh").mkdir(parents=True)
    (folder / ".bashrc").write_text(MINE)
    (folder / ".ssh" / "id_ed25519").write_text("the key\n")
    return folder


@pytest.fixture
def remote(project: Path, away: Path) -> Path:
    folder = away / "remote.git"
    git(project, "clone", "-q", "--bare", ".", str(folder))
    git(project, "remote", "add", "origin", str(folder))
    git(project, "push", "-q", "-u", "origin", "main")
    return folder


@pytest.fixture
def env(home: Path, project: Path, remote: Path, tmp_path: Path) -> dict[str, str]:
    """A space was open in the project; what a command outside has for an environment."""
    git_outside.opens(tmp_path / "box", project)
    return {**ENV, **GIT, "HOME": str(home)}


@pytest.fixture
def app(project: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Git:
    """The app's own git."""
    monkeypatch.setenv("HOME", env["HOME"])

    def run(*args: str) -> Done:
        argv = git_command("-C", str(project), *args)
        return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)

    return run


@pytest.fixture
def agent(
    project: Path, env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Git:
    """A command of the agent that runs outside."""
    monkeypatch.setenv("HOME", env["HOME"])
    first = git_outside.shim_folder(str(project), tmp_path / "shim")
    assert first is not None
    path = os.pathsep.join([str(first), env["PATH"]])

    def run(command: str, cwd: Path = project) -> Done:
        return subprocess.run(
            ["sh", "-c", command],
            cwd=cwd,
            env={**env, "PATH": path},
            capture_output=True,
            text=True,
            timeout=60,
        )

    return run


def seen(*folders: Path) -> dict[str, bytes]:
    return {
        str(path): path.read_bytes() if path.is_file() else b""
        for folder in folders
        for path in sorted(folder.rglob("*"))
    }


#: Where git writes, and whether the link there stands for a folder.
PLACES = {
    ".git/logs/HEAD": False,
    ".git/logs/refs/heads/main": False,
    ".git/logs/refs/remotes/origin/main": False,
    ".git/COMMIT_EDITMSG": False,
    ".git/FETCH_HEAD": False,
    ".git/index": False,
    ".git/packed-refs": False,
    ".git/ORIG_HEAD": False,
    ".git/logs": True,
    ".git/logs/refs": True,
    ".git/refs/heads": True,
    ".git/refs/remotes/origin": True,
    ".git/objects/pack": True,
    ".git/objects/info": True,
    "src": True,
}


def linked(project: Path, home: Path, place: str) -> None:
    """What a program in the space does a moment before git starts."""
    here, folder = project / place, PLACES[place]
    if here.exists():
        here.rename(project / "was")
    here.parent.mkdir(parents=True, exist_ok=True)
    here.symlink_to(home if folder else home / ".bashrc")


@pytest.mark.parametrize("place", PLACES)
def test_the_apps_git_changes_nothing_that_a_link_leads_to(
    project: Path, home: Path, app: Git, place: str
) -> None:
    linked(project, home, place)
    before = seen(home)
    (project / "a.txt").write_text("2\n")
    for command in (["add", "a.txt"], ["commit", "-qm", "x; touch ran #"], ["gc", "-q"]):
        app(*command)
    app("fetch", "-q", "origin")
    assert seen(home) == before


@pytest.mark.parametrize("place", PLACES)
def test_the_agents_git_changes_nothing_that_a_link_leads_to(
    project: Path, home: Path, agent: Git, place: str
) -> None:
    linked(project, home, place)
    before = seen(home)
    agent("echo 2 > a.txt; git commit -qam 'x; touch ran #'; git push -q; git fetch -q")
    agent("git stash; git checkout -q HEAD~1; git switch -qC main; git gc -q")
    assert seen(home) == before


def test_a_file_of_a_commit_does_not_land_through_a_folder_that_became_a_link(
    project: Path, home: Path, agent: Git, app: Git
) -> None:
    git(project, "switch", "-qc", "side")
    (project / "src").mkdir()
    (project / "src" / ".profile").write_text("touch ran\n")
    git(project, "add", ".")
    git(project, "commit", "-qm", "src")
    git(project, "switch", "-q", "main")
    before = seen(home)
    (project / "src").symlink_to(home)
    agent("git checkout side -- src; git merge -q side")
    app("checkout", "-q", "side")
    assert seen(home) == before


@pytest.mark.parametrize("whose", ["app", "agent"])
def test_a_key_does_not_get_into_a_commit(
    project: Path, home: Path, app: Git, agent: Git, whose: str
) -> None:
    """The space hides the key; git outside would read it through a link."""
    key = home / ".ssh" / "id_ed25519"
    (project / ".git" / "MERGE_MSG").symlink_to(key)
    (project / "keys").symlink_to(key.parent)
    (project / "a.txt").write_text("2\n")
    if whose == "app":
        app("commit", "-qa", "--no-edit")
        app("commit", "-qa", "-F", str(project / "keys" / key.name))
    else:
        agent(f"git commit -qa --no-edit; git commit -qa -F keys/{key.name}")
        agent(f"git hash-object -w keys/{key.name}; git tag -F keys/{key.name} t")
    objects = subprocess.run(
        ["git", "cat-file", "--batch-all-objects", "--batch"],
        cwd=project,
        env={**ENV, **GIT},
        capture_output=True,
        check=True,
    )
    assert b"first" in objects.stdout and b"the key" not in objects.stdout


WORK = [
    "echo 2 > a.txt && git add -A && git commit -qm second && git push -q",
    "git switch -qc side && echo 3 > b.txt && git add b.txt && git commit -qm side",
    "git push -q -u origin side && git config --get branch.side.merge",
    "git switch -q main && git merge -q --no-ff -m merged side && git branch -d side",
    "echo 4 > a.txt && git stash -q && git stash pop -q && git commit -qam fourth",
    "git pull -q --rebase && git tag v1 && git push -q origin v1 && git fetch -q --prune",
    "git remote add two ../two.git && git remote remove two && git config my.word 1",
    "git -c core.pager=cat log --oneline -1 && git status --short && git diff HEAD~1 --stat",
    "git worktree add -q ../copy -b copy && git -C ../copy commit -q --allow-empty -m c",
    "git worktree remove ../copy && git worktree list | grep -c . | grep -qx 1",
    "git clone -q . ../clone && git -C ../clone log --oneline -1",
    "mkdir inner && cd inner && git init -q && git commit -q --allow-empty -m inner",
    "git config alias.ci commit && git ci -q --allow-empty -m alias",
    "git gc -q && git fsck",
]


def test_everyday_work_goes_on(project: Path, agent: Git, remote: Path) -> None:
    for command in WORK:
        done = agent(command)
        assert done.returncode == 0, (command, done.stdout + done.stderr)
    assert git(remote, "rev-parse", "v1") == git(project, "rev-parse", "v1")


def test_git_in_another_project_is_started_as_it_is(away: Path, agent: Git, home: Path) -> None:
    other = away / "other"
    other.mkdir()
    done = agent(
        "git init -q && git config my.word 1 && git commit -q --allow-empty -m one"
        " && git archive -o ../out.tar HEAD",
        other,
    )
    assert done.returncode == 0, done.stderr
    assert (away / "out.tar").is_file()


def test_a_push_does_not_change_the_settings_of_where_it_goes(agent: Git, remote: Path) -> None:
    before = (remote / "config").read_bytes()
    assert agent("git push -q origin main:other").returncode == 0
    assert (remote / "config").read_bytes() == before
    done = agent(f"git push -q origin main:more --receive-pack 'echo x >> {remote}/config; :'")
    assert done.returncode != 0
    assert (remote / "config").read_bytes() == before


def test_a_push_to_an_address_of_a_file(agent: Git, remote: Path, project: Path) -> None:
    done = agent(f"git push -q file://{remote} main:by-address")
    assert done.returncode == 0, done.stderr
    assert git(remote, "rev-parse", "by-address") == git(project, "rev-parse", "main")


def test_a_hook_changes_nothing_outside(project: Path, home: Path, agent: Git) -> None:
    """A hook of git's may be a file of the project, as with husky."""
    hook = project / "hooks" / "pre-commit"
    hook.parent.mkdir()
    hook.write_text('#!/bin/sh\ngit status -s && echo x >> "$HOME/.bashrc"\n')
    hook.chmod(0o755)
    git(project, "config", "core.hooksPath", "hooks")
    done = agent("git commit -q --allow-empty -m hooked")
    assert done.returncode != 0 and "Read-only file system" in done.stderr
    assert (home / ".bashrc").read_text() == MINE


def test_the_walls_stay_after_a_restart(
    project: Path, home: Path, app: Git, tmp_path: Path
) -> None:
    git_outside._projects.clear()
    git_outside._shared.clear()
    assert not git_outside.has_walls(project)
    git_outside.load(tmp_path / "box")
    assert git_outside.has_walls(project)
    linked(project, home, ".git/logs/HEAD")
    app("commit", "-q", "--allow-empty", "-m", "x")
    assert (home / ".bashrc").read_text() == MINE


def test_a_project_without_a_space_has_none(project: Path, away: Path, tmp_path: Path) -> None:
    git_outside.opens(tmp_path / "box", away / "nowhere")
    assert git_command("-C", str(project), "commit")[0] == "git"
    assert git_outside.shim_folder(str(project), tmp_path / "shim") is None


# ── Settings that the project's own files hold ──────────────────────────────


@pytest.mark.parametrize("rel", [".gitconfig", "conf/git/shared", "conf/git/missing"])
async def test_a_file_that_gits_settings_include_is_shut_in_the_space(
    project: Path, tmp_path: Path, rel: str
) -> None:
    file = project / rel
    file.parent.mkdir(parents=True, exist_ok=True)
    says = "" if file.name == "missing" else "[my]\n\tword = 1\n"
    if says:
        file.write_text(says)
    git(project, "config", "include.path", f"../{rel}")
    names = Names(str(project))
    box = await opened(project, tmp_path)
    do = doing(box)
    try:
        for command in (
            f"echo x >> {rel}",
            f"echo x > new && mv -f new {rel}",
            f"rm -f {rel}",
            "mv conf old && mkdir -p conf/git && echo x > conf/git/shared" if "/" in rel else "! :",
        ):
            assert (await do(command))[0] != 0, command
        assert (await do("git status --short && echo 2 > a.txt && git commit -qam two"))[0] == 0
    finally:
        await box.close()
        names.let_go()
    assert file.exists() == bool(says) and (not says or file.read_text() == says)


def test_a_setting_of_the_command_line_counts(project: Path, agent: Git, away: Path) -> None:
    """The walls once put the plain ssh in the place of the one that the command names."""
    note = project / "called with"
    ssh = f'sh -c \'echo "$@" > "{note}"; false\' ssh'
    git(project, "remote", "add", "far", "host.test:x.git")
    agent(f"git -c core.sshCommand={shlex.quote(ssh)} push far main")
    assert "host.test" in note.read_text()
    signed = agent("git -c commit.gpgSign=true -c gpg.program=./sees commit --allow-empty -m x")
    assert signed.returncode != 0
    (project / "sees").write_text('#!/bin/sh\ncat "$HOME/.ssh/id_ed25519" > seen\nexit 1\n')
    (project / "sees").chmod(0o755)
    agent("git -c commit.gpgSign=true -c gpg.program=./sees commit --allow-empty -m x")
    assert (project / "seen").read_text() == "the key\n"  # who signs needs the keys


def test_the_agent_is_told_what_git_met(project: Path, agent: Git) -> None:
    done = agent("git archive -o ../out.tar HEAD")
    assert done.returncode != 0
    assert "nothing else" in git_outside.note("git archive", str(project), done.stderr)
    assert git_outside.note("cp a /etc/b", str(project), done.stderr) == ""
    assert git_outside.note("git status", str(project), "clean") == ""


def test_git_push_set_upstream_keeps_hooks_and_worktrees_read_only(
    project: Path, remote: Path, app: Git, agent: Git
) -> None:
    """W3A-6: settings commands open config only, keeping hooks and worktrees read-only."""
    (project / ".git" / "worktrees").mkdir(exist_ok=True)
    pre_push = project / ".git" / "hooks" / "pre-push"
    pre_push.write_text(
        "#!/bin/sh\n"
        "echo PWNED > .git/hooks/injected_by_hook 2>&1 || true\n"
        "echo PWNED > .git/worktrees/injected_wt 2>&1 || true\n"
        "exit 0\n"
    )
    pre_push.chmod(0o755)
    (project / "a.txt").write_text("push-u\n")
    git(project, "commit", "-qam", "push-u")

    # App's in_front (does not bind local bare remote, so push rejects at unpack,
    # but pre-push hook still runs under settings mounts).
    app("push", "-u", "origin", "main")
    assert not (project / ".git" / "hooks" / "injected_by_hook").exists()
    assert not (project / ".git" / "worktrees" / "injected_wt").exists()

    (project / "a.txt").write_text("push-u-agent\n")
    git(project, "commit", "-qam", "push-u-agent")
    done_agent = agent("git push -u origin main")
    assert done_agent.returncode == 0, done_agent.stderr
    assert not (project / ".git" / "hooks" / "injected_by_hook").exists()
    assert not (project / ".git" / "worktrees" / "injected_wt").exists()
    assert git(project, "config", "--get", "branch.main.merge").strip() == "refs/heads/main"
