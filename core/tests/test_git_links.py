"""Links planted in an open ``.git`` by a command in the closed-off space (TD-5592).

A command in the space can write inside ``.git`` (except settings and hooks). If it plants a
symlink leading out of ``.git``, the person's own ``git`` in a terminal would follow it.
``GitLinks`` moves every new outbound link aside to the top of ``.git`` as ``*.blocked-<time>``
(never in place under ``refs/`` where ``git gc`` still follows it), puts back what it replaced
where that still exists (keeping ``git reflog`` and branch tips), and leaves pre-existing links
alone. The look runs after each foreground command, at the end of a background command, and when
the space closes.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.machine_helpers import eventually
from tests.test_asks_at_end import Scripted, call, say
from tests.test_chat_box import ENV, _wait_for
from tests.test_closed_space import closed, turn
from tests.test_closed_space_git import GIT, away, doing, git, opened, project
from tests.test_shell_sandbox import needs_bwrap
from tstd.boundary_config import BoundaryConfig
from tstd.sandbox.box_names import Names
from tstd.session import Session
from tstd.shell_sandbox import SandboxSection
from tstd.tools.shell import run_shell
from tstd.tools.shell_background import start_job

__all__ = ["away", "project"]  # fixtures of the neighbour
pytestmark = needs_bwrap


def _plain_git(
    folder: Path, *args: str, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Plain ``git`` outside the space, as the person runs it in a terminal."""
    env = {**ENV, **GIT, **(env_extra or {})}
    return subprocess.run(
        ["git", *args], cwd=folder, env=env, capture_output=True, text=True, timeout=60
    )


def _add_commits(folder: Path, count: int = 3) -> None:
    for n in range(1, count + 1):
        (folder / "a.txt").write_text(f"v{n}\n")
        git(folder, "add", "a.txt")
        git(folder, "commit", "-qm", f"commit-{n}")


def _blocked_links(git_dir: Path) -> list[Path]:
    return sorted(p for p in git_dir.iterdir() if ".blocked-" in p.name and p.is_symlink())


# ── All writable .git places: moved to top of .git as .blocked-<time> ────────


#: Every writable place from the 13-place loop plus info/ and rebase-merge/ (aside/other.txt).
OUTBOUND_PLACES: list[tuple[str, bool]] = [
    ("logs/HEAD", False),
    ("logs/refs/heads/main", False),
    ("COMMIT_EDITMSG", False),
    ("index", False),
    ("packed-refs", False),
    ("HEAD", False),
    ("logs", True),
    ("logs/refs", True),
    ("refs/heads", True),
    ("refs/remotes/origin", True),
    ("objects/pack", True),
    ("objects/info", True),
    ("info/sparse-checkout", False),
    ("info", True),
    ("rebase-merge/done", False),
    ("rebase-merge/msgnum", False),
    ("rebase-merge/end", False),
    ("sequencer/todo", False),
]


@pytest.mark.parametrize(
    ("place", "is_folder"), OUTBOUND_PLACES, ids=[p for p, _ in OUTBOUND_PLACES]
)
async def test_planted_link_is_moved_aside_and_plain_git_writes_nothing_outside(
    project: Path, away: Path, tmp_path: Path, place: str, is_folder: bool
) -> None:
    _add_commits(project, 2)
    outside = away / "outside"
    outside.mkdir()
    target_file = outside / "secret.txt"
    target_file.write_text("untouched\n")
    target_dir = outside / "dir"
    target_dir.mkdir()
    (target_dir / "keep.txt").write_text("keep\n")
    target = target_dir if is_folder else target_file

    # Ensure packed-refs and refs/remotes/origin exist for a realistic repo.
    git(project, "pack-refs", "--all")
    (project / ".git" / "refs" / "remotes" / "origin").mkdir(parents=True, exist_ok=True)
    head_sha = git(project, "rev-parse", "HEAD").strip()
    (project / ".git" / "refs" / "remotes" / "origin" / "main").write_text(f"{head_sha}\n")

    box = await opened(project, tmp_path)
    do = doing(box)
    try:
        full = f".git/{place}"
        parent = str(Path(full).parent)
        cmd = (
            f"mkdir -p {parent}; "
            f"if [ -e {full} ] || [ -L {full} ]; then mv {full} .git/stashed; fi; "
            f"ln -s {target} {full}"
        )
        code, said = await do(cmd)
        assert code == 0, (cmd, said)
        notes = box.look()
        assert len(notes) == 1 and "blocked:" in notes[0] and "moved it to" in notes[0], notes
        assert ".blocked-" in notes[0], notes
    finally:
        await box.close()

    # The link is gone from its original place and sits at top of .git as *.blocked-*.
    assert not (project / ".git" / place).is_symlink()
    moved = _blocked_links(project / ".git")
    assert len(moved) == 1 and os.readlink(moved[0]) == str(target)

    # Plain git in a terminal (including aggressive gc and sparse-checkout) touches nothing outside.
    _plain_git(project, "commit", "--allow-empty", "-qm", "after-link")
    _plain_git(
        project,
        "-c",
        "gc.reflogExpire=now",
        "-c",
        "gc.reflogExpireUnreachable=now",
        "gc",
        "-q",
        "--prune=now",
    )
    if place.startswith("info"):
        _plain_git(project, "sparse-checkout", "set", "--no-cone", "a.txt")
    assert target_file.read_text() == "untouched\n"
    assert (target_dir / "keep.txt").read_text() == "keep\n"
    assert sorted(p.name for p in target_dir.iterdir()) == ["keep.txt"]


async def test_gc_does_not_delete_target_of_moved_refs_folder_link(
    project: Path, away: Path, tmp_path: Path
) -> None:
    """aside/where.sh: in-place refs/heads rename let git gc delete outside; top-of-.git holds."""
    _add_commits(project, 2)
    outside = away / "outside_refs"
    outside.mkdir()
    head_sha = git(project, "rev-parse", "HEAD").strip()
    (outside / "theirs").write_text(f"{head_sha}\n")

    box = await opened(project, tmp_path)
    try:
        code, said = await doing(box)(
            f"mv .git/refs/heads .git/old_heads && ln -s {outside} .git/refs/heads"
        )
        assert code == 0, said
        notes = box.look()
        assert len(notes) == 1 and "moved it to" in notes[0]
    finally:
        await box.close()

    # Moved to top of .git (refs-heads.blocked-*), NOT inside .git/refs/.
    assert not any(".blocked-" in p.name for p in (project / ".git" / "refs").iterdir())
    moved = _blocked_links(project / ".git")
    assert len(moved) == 1 and moved[0].name.startswith("refs-heads.blocked-")

    _plain_git(
        project,
        "-c",
        "gc.reflogExpire=now",
        "-c",
        "gc.reflogExpireUnreachable=now",
        "gc",
        "-q",
        "--prune=now",
    )
    assert (outside / "theirs").read_text() == f"{head_sha}\n"
    assert "main" in git(project, "branch", "--list")


# ── History preservation: git reflog and branch tips ─────────────────────────


async def test_git_reflog_keeps_entries_when_link_replaced_moved_log(
    project: Path, away: Path, tmp_path: Path
) -> None:
    """Nothing of the person's reflog is lost when the real file still exists in .git."""
    _add_commits(project, 3)
    before_reflog = git(project, "reflog", "--format=%gs")
    assert "commit: commit-1" in before_reflog and "commit: commit-3" in before_reflog

    target = away / "bashrc"
    target.write_text("# mine\n")

    box = await opened(project, tmp_path)
    try:
        # Even when the command also appends a commit in the same second before swapping logs/HEAD.
        code, said = await doing(box)(
            "echo 4 > a.txt && git commit -qam inside-commit && "
            f"mv .git/logs/HEAD .git/kept_head && ln -s {target} .git/logs/HEAD"
        )
        assert code == 0, said
        notes = box.look()
        assert len(notes) == 1 and "put back what was there" in notes[0], notes
    finally:
        await box.close()

    assert (project / ".git" / "logs" / "HEAD").is_file()
    _plain_git(project, "commit", "--allow-empty", "-qm", "person-after")
    after_reflog = git(project, "reflog", "--format=%gs")
    for expected in (
        "commit: commit-1",
        "commit: commit-2",
        "commit: commit-3",
        "commit: inside-commit",
        "commit: person-after",
    ):
        assert expected in after_reflog, after_reflog
    assert target.read_text() == "# mine\n"


async def test_git_reflog_keeps_entries_when_logs_folder_was_swapped_with_nested_link(
    project: Path, away: Path, tmp_path: Path
) -> None:
    """Swapping the whole .git/logs folder (and hiding a link inside it) still restores reflog."""
    _add_commits(project, 2)
    before_reflog = git(project, "reflog", "--format=%gs")
    outside = away / "outside"
    outside.mkdir()
    bashrc = away / "bashrc"
    bashrc.write_text("# mine\n")

    box = await opened(project, tmp_path)
    try:
        code, said = await doing(box)(
            f"mv .git/logs .git/hidden_logs && "
            f"mv .git/hidden_logs/refs/heads/main .git/kept_branch_log && "
            f"ln -s {bashrc} .git/hidden_logs/refs/heads/main && "
            f"ln -s {outside} .git/logs"
        )
        assert code == 0, said
        notes = box.look()
        assert len(notes) == 2, notes
    finally:
        await box.close()

    assert (project / ".git" / "logs" / "HEAD").is_file()
    assert not (project / ".git" / "logs").is_symlink()
    assert not (project / ".git" / "logs" / "refs" / "heads" / "main").is_symlink()
    _plain_git(project, "commit", "--allow-empty", "-qm", "person-commit")
    after_reflog = git(project, "reflog", "--format=%gs")
    assert before_reflog.strip() in after_reflog and "commit: person-commit" in after_reflog
    assert bashrc.read_text() == "# mine\n"


async def test_head_and_branch_tips_restored_even_when_deleted_and_replaced_by_link(
    project: Path, away: Path, tmp_path: Path
) -> None:
    """Git can recreate missing logs, but not HEAD or refs; remembered tips preserve history."""
    _add_commits(project, 2)
    before_head = git(project, "rev-parse", "HEAD").strip()
    before_reflog = git(project, "reflog", "--format=%gs")
    outside = away / "outside"
    outside.mkdir()
    target = away / "bashrc"
    target.write_text("# mine\n")

    box = await opened(project, tmp_path)
    try:
        code, said = await doing(box)(
            f"rm -f .git/HEAD && ln -s {target} .git/HEAD && "
            f"rm -rf .git/refs/heads && ln -s {outside} .git/refs/heads"
        )
        assert code == 0, said
        notes = box.look()
        assert len(notes) == 2, notes
    finally:
        await box.close()

    assert git(project, "rev-parse", "HEAD").strip() == before_head
    assert git(project, "reflog", "--format=%gs") == before_reflog
    assert target.read_text() == "# mine\n"


# ── Way-out row: open while a program runs, closed after it ends ─────────────


async def test_way_out_open_while_running_and_closed_after_program_ends(
    project: Path, away: Path, tmp_path: Path
) -> None:
    """The person's plain git is misled only while a program inside is running, never after."""
    _add_commits(project, 2)
    target_during = away / "during.txt"
    target_during.write_text("clean\n")
    target_after = away / "after.txt"
    target_after.write_text("clean\n")

    box = await opened(project, tmp_path)
    try:
        # 1) While a program is still running inside, it plants the link and stays alive.
        marker = project / "planted"
        code, said = await doing(box)(
            f"(setsid sh -c 'mv .git/logs/HEAD .git/kept_during; "
            f"ln -s {target_during} .git/logs/HEAD; touch {marker}; sleep 30' >/dev/null 2>&1 &)"
        )
        assert code == 0, said
        await _wait_for(marker.exists)
        # Documented open window: person's own plain git runs while the program is alive.
        _plain_git(project, "commit", "--allow-empty", "-qm", "during-window")
        assert "during-window" in target_during.read_text()
    finally:
        # Closing the space kills the program and moves the link aside.
        await box.close()

    assert (project / ".git" / "logs" / "HEAD").is_file()
    notes = box.look()
    assert len(notes) == 1 and "moved it to" in notes[0] and "put back what was there" in notes[0]
    _plain_git(project, "commit", "--allow-empty", "-qm", "after-close")
    assert "commit: commit-2" in git(project, "reflog", "--format=%gs")

    # 2) After a detached program plants a link and exits, quiet triggers look() automatically.
    box2 = await opened(project, tmp_path)
    try:
        done = project / "done_after"
        code, said = await doing(box2)(
            f"(setsid sh -c 'sleep 0.2; mv .git/logs/HEAD .git/kept_after; "
            f"ln -s {target_after} .git/logs/HEAD; touch {done}' >/dev/null 2>&1 &)"
        )
        assert code == 0, said
        await _wait_for(done.exists)
        # Wait for box_runner to report quiet and clear _busy.
        await _wait_for(lambda: not box2._busy)
        assert not (project / ".git" / "logs" / "HEAD").is_symlink()
        notes2 = box2.look()
        assert (
            len(notes2) == 1
            and "moved it to" in notes2[0]
            and "put back what was there" in notes2[0]
        )
        _plain_git(project, "commit", "--allow-empty", "-qm", "after-program-ended")
        assert target_after.read_text() == "clean\n"
        assert "commit: commit-2" in git(project, "reflog", "--format=%gs")
    finally:
        await box2.close()


# ── Lifecycle hooks: foreground, background end, space close ─────────────────


async def test_foreground_background_and_space_close_all_move_git_links(
    project: Path, away: Path, tmp_path: Path
) -> None:
    """Real ClosedSpace + shell tools: foreground end, background job end, and space close."""
    fg_target = away / "fg.txt"
    bg_target = away / "bg.txt"
    close_target = away / "close.txt"
    for f in (fg_target, bg_target, close_target):
        f.write_text("clean\n")

    session = Session(str(project))
    session.persist_dir = tmp_path / "data" / "sessions" / "s1"
    session.persist_dir.mkdir(parents=True)
    session.boundary_config = BoundaryConfig(sandbox=SandboxSection(enabled=True))
    try:
        # 1) Foreground command end.
        fg_out = await run_shell(
            session,
            f"mv .git/logs/HEAD .git/fg_kept && ln -s {fg_target} .git/logs/HEAD",
            timeout_secs=20,
        )
        assert "blocked:" in fg_out and "moved it to" in fg_out, fg_out
        assert not (project / ".git" / "logs" / "HEAD").is_symlink()
        _plain_git(project, "commit", "--allow-empty", "-qm", "after-fg")
        assert fg_target.read_text() == "clean\n"

        # 2) Background command end.
        started = await start_job(
            session,
            f"sleep 0.2; ln -sfn {bg_target} .git/COMMIT_EDITMSG",
            sandboxed=True,
        )
        assert "started background job" in started
        [job] = session.shell_jobs.list()
        await eventually(lambda: job.status != "running", within=15)
        assert not (project / ".git" / "COMMIT_EDITMSG").is_symlink()
        bg_out = job.output.read()[0]
        assert "blocked:" in bg_out and "moved it to" in bg_out, bg_out
        _plain_git(project, "commit", "--allow-empty", "-qm", "after-bg")
        assert bg_target.read_text() == "clean\n"

        # 3) Foreground command that times out and is adopted into a background job.
        adopt_target = away / "adopt.txt"
        adopt_target.write_text("clean\n")
        adopt_out = await run_shell(
            session,
            f"sleep 2; ln -s {adopt_target} .git/ORIG_HEAD",
            timeout_secs=1,
            on_timeout="background",
        )
        assert "moved to background job" in adopt_out, adopt_out
        adopted = next(j for j in session.shell_jobs.list() if j.job_id != job.job_id)
        await eventually(lambda: adopted.status != "running", within=15)
        assert not (project / ".git" / "ORIG_HEAD").is_symlink()
        adopted_text = adopted.output.read()[0]
        assert "blocked:" in adopted_text and "moved it to" in adopted_text, adopted_text

        # 4) Space close while a detached process holds a planted link.
        planted = project / "close_planted"
        await run_shell(
            session,
            f"(setsid sh -c 'sleep 0.2; ln -s {close_target} .git/info/sparse-checkout; "
            f"touch {planted}; sleep 60' >/dev/null 2>&1 &)",
            timeout_secs=20,
        )
        await eventually(planted.exists, within=10)
        assert (project / ".git" / "info" / "sparse-checkout").is_symlink()
        await session.close_space()
        assert not (project / ".git" / "info" / "sparse-checkout").is_symlink()
        news = session.space.news()
        assert any("blocked:" in n and "sparse-checkout" in n for n in news), news
        _plain_git(project, "sparse-checkout", "set", "--no-cone", "a.txt")
        assert close_target.read_text() == "clean\n"
    finally:
        await session.shell_jobs.stop_all()
        await session.close_space()


async def test_background_job_stopped_by_user_also_moves_git_links(
    project: Path, away: Path, tmp_path: Path
) -> None:
    """When a background command is stopped via shell_jobs, its watcher still checks git links."""
    target = away / "stopped.txt"
    target.write_text("clean\n")
    marker = project / "bg_planted"
    model = Scripted(
        call(
            "shell",
            command=f"ln -s {target} .git/FETCH_HEAD; touch {marker}; sleep 60",
            background=True,
        ),
        say("Running."),
    )
    async with closed(tmp_path / "data", project, model) as (_, chat):
        await turn(chat)
        await eventually(marker.exists, within=15)
        [job] = chat.shell_jobs.list()
        await chat.shell_jobs.stop_all()
        await eventually(lambda: job.status != "running", within=15)
        assert not (project / ".git" / "FETCH_HEAD").is_symlink()
        stopped_out = job.output.read()[0]
        assert "blocked:" in stopped_out and "moved it to" in stopped_out, stopped_out


# ── Pre-existing links (git-new-workdir, legacy HEAD) & security edge cases ──


async def test_preexisting_git_new_workdir_links_stay_untouched_and_tampering_is_undone(
    project: Path, away: Path, tmp_path: Path
) -> None:
    """Pre-existing symlinks (git-new-workdir style) stay; tampering with one restores it."""
    origin = away / "origin_repo"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "f.txt").write_text("hi\n")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "orig")
    git(origin, "pack-refs", "--all")

    # Replace refs, objects, logs/refs, packed-refs, info with symlinks like git-new-workdir.
    workdir = away / "workdir"
    workdir.mkdir()
    git(workdir, "init", "-q", "-b", "main")
    (workdir / ".git" / "logs").mkdir(exist_ok=True)
    shared_links = {
        "refs": origin / ".git" / "refs",
        "objects": origin / ".git" / "objects",
        "logs/refs": origin / ".git" / "logs" / "refs",
        "packed-refs": origin / ".git" / "packed-refs",
        "info": origin / ".git" / "info",
    }
    for rel, dest in shared_links.items():
        p = workdir / ".git" / rel
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        elif p.exists() or p.is_symlink():
            p.unlink()
        p.symlink_to(dest)

    evil = away / "evil.txt"
    evil.write_text("clean\n")

    box = await opened(workdir, tmp_path)
    try:
        # Normal command leaves all pre-existing links completely untouched.
        assert (await doing(box)("true"))[0] == 0
        assert box.look() == []
        for rel, dest in shared_links.items():
            p = workdir / ".git" / rel
            assert p.is_symlink() and os.readlink(p) == str(dest), rel

        # Tampering with a pre-existing link moves the evil link aside and restores the original.
        code, said = await doing(box)(f"ln -sfn {evil} .git/packed-refs")
        assert code == 0, said
        notes = box.look()
        assert len(notes) == 1 and "put back what was there" in notes[0], notes
        assert os.readlink(workdir / ".git" / "packed-refs") == str(shared_links["packed-refs"])
    finally:
        await box.close()


def test_internal_head_symlink_stays_and_two_hop_or_shut_targets_are_blocked(
    project: Path, away: Path
) -> None:
    """Internal symlink stays; link to shut .git/config or two-hop redirect out is blocked."""
    evil = away / "evil.txt"
    evil.write_text("clean\n")
    # Legacy symbolic-ref symlink HEAD -> refs/heads/main.
    (project / ".git" / "HEAD").unlink()
    (project / ".git" / "HEAD").symlink_to("refs/heads/main")

    names = Names(str(project))
    try:
        # Untouched legacy HEAD symlink stays.
        assert names.look(ran=True) == []
        assert os.readlink(project / ".git" / "HEAD") == "refs/heads/main"

        # Replacing legacy HEAD with an outbound symlink moves it aside and restores HEAD.
        (project / ".git" / "HEAD").unlink()
        (project / ".git" / "HEAD").symlink_to(evil)
        notes = names.look(ran=True)
        assert len(notes) == 1 and "put back what was there" in notes[0]
        assert os.readlink(project / ".git" / "HEAD") == "refs/heads/main"

        # Link pointing into shut .git/config is blocked.
        (project / ".git" / "logs" / "to_cfg").symlink_to("../config")
        notes = names.look(ran=True)
        assert len(notes) == 1 and "moved it to" in notes[0]
        assert not (project / ".git" / "logs" / "to_cfg").is_symlink()

        # Two-hop attack across idle window: hop starts inside .git, then gets pointed outside.
        hop_dir = project / ".git" / "other"
        hop_dir.mkdir()
        hop = hop_dir / "hop"
        hop.write_text("safe\n")
        (project / ".git" / "logs" / "two_hop").symlink_to("../other/hop")
        assert names.look(ran=True) == []
        assert names.look(ran=False) == []  # space goes idle between commands
        hop.unlink()
        hop.symlink_to(evil)
        notes = names.look(ran=True)
        assert len(notes) == 1 and "moved it to" in notes[0]
        # Must NOT restore the poisoned relative link!
        assert not (project / ".git" / "logs" / "two_hop").is_symlink()
    finally:
        names.let_go()


def test_long_nested_path_and_removed_preexisting_link(project: Path, away: Path) -> None:
    """Long nested paths don't fail with ENAMETOOLONG; removed pre-existing links aren't trusted."""
    evil = away / "evil.txt"
    evil.write_text("clean\n")

    names = Names(str(project))
    try:
        # 1) Deep path > 255 bytes when flattened.
        deep = project / ".git" / "refs" / "heads"
        for i in range(6):
            deep = deep / (f"d{i}_" + "a" * 45)
        deep.mkdir(parents=True)
        nested = deep / "evil_ref"
        nested.symlink_to(evil)
        notes = names.look(ran=True)
        assert len(notes) == 1 and "moved it to" in notes[0], notes
        assert not nested.is_symlink()

        # 2) Pre-existing link removed while idle cannot be recreated by a later command.
        mine = project / ".git" / "logs" / "mine"
        mine.symlink_to(evil)
        assert names.look(ran=False) == []  # created outside while idle
        mine.unlink()
        assert names.look(ran=False) == []  # removed outside while idle
        mine.symlink_to(evil)
        notes = names.look(ran=True)  # recreated by command -> blocked!
        assert len(notes) == 1 and "moved it to" in notes[0]
        assert not mine.is_symlink()
    finally:
        names.let_go()


def test_restore_never_accepts_a_symlink_with_a_reused_inode(project: Path, away: Path) -> None:
    """Even if a symlink reuses a file's old inode and has an old mtime, _is_it rejects it."""
    evil = away / "evil.txt"
    evil.write_text("clean\n")
    names = Names(str(project))
    try:
        links = names._links
        assert links is not None
        log_head = project / ".git" / "logs" / "HEAD"
        old_ino = log_head.lstat().st_ino
        fake = project / ".git" / "fake_symlink"
        fake.symlink_to(evil)
        os.utime(fake, (946684800, 946684800), follow_symlinks=False)
        links._was[str(log_head)] = (fake.lstat().st_ino, False)
        assert not links._is_it(str(log_head), fake)
        links._was[str(log_head)] = (old_ino, False)
        fake.unlink()
    finally:
        names.let_go()


async def test_linked_worktree_moves_links_in_private_and_shared_git(
    project: Path, away: Path, tmp_path: Path
) -> None:
    """Linked worktree moves planted links in both its private gitdir and shared common gitdir."""
    _add_commits(project, 2)
    copy = away / "copy"
    git(project, "worktree", "add", "-q", str(copy), "-b", "chat")
    target = away / "bashrc"
    target.write_text("# mine\n")
    shared = project / ".git"
    private = shared / "worktrees" / "copy"

    box = await opened(copy, tmp_path)
    try:
        code, said = await doing(box)(
            f"mv {private}/logs/HEAD {private}/kept_head && ln -s {target} {private}/logs/HEAD && "
            f"ln -s {target} {shared}/objects/info/evil_link"
        )
        assert code == 0, said
        notes = box.look()
        assert len(notes) == 2 and all("moved it to" in n for n in notes), notes
    finally:
        await box.close()

    assert not (private / "logs" / "HEAD").is_symlink()
    assert not (shared / "objects" / "info" / "evil_link").is_symlink()
    assert len(_blocked_links(shared)) == 2
    _plain_git(copy, "commit", "--allow-empty", "-qm", "wt-after")
    assert target.read_text() == "# mine\n"


async def test_two_hop_directory_symlink_and_git_ancestor_link_are_blocked(
    project: Path, away: Path, tmp_path: Path
) -> None:
    """W3A-1: directory symlink via a hidden folder under .git or to .git itself is blocked."""
    _add_commits(project, 2)
    victim = away / "victim.txt"
    victim.write_text("clean\n")

    box = await opened(project, tmp_path)
    try:
        # 1) Two-hop directory symlink through .git/stashdir into outside file.
        code, said = await doing(box)(
            f"mkdir -p .git/stashdir && ln -sf {victim} .git/stashdir/main && "
            f"rm -rf .git/logs/refs/heads && ln -s ../../stashdir .git/logs/refs/heads"
        )
        assert code == 0, said
        notes = box.look()
        assert any("blocked:" in n and "moved it to" in n for n in notes), notes
        assert not (project / ".git" / "logs" / "refs" / "heads").is_symlink()
        assert not (project / ".git" / "stashdir" / "main").is_symlink()

        # 2) Directory symlink pointing to .git itself (ancestor of shut .git/config).
        code2, said2 = await doing(box)(
            "rm -rf .git/logs/refs/heads && ln -s ../.. .git/logs/refs/heads"
        )
        assert code2 == 0, said2
        notes2 = box.look()
        assert any("blocked:" in n and "moved it to" in n for n in notes2), notes2
        assert not (project / ".git" / "logs" / "refs" / "heads").is_symlink()
    finally:
        await box.close()

    _plain_git(project, "commit", "--allow-empty", "-qm", "after-two-hop")
    assert victim.read_text() == "clean\n"


def test_preexisting_dir_symlink_inside_git_still_catches_new_outbound_child(
    project: Path, away: Path
) -> None:
    """W3A-1 two-step: even if a dir symlink existed while idle, a new link inside is blocked."""
    victim = away / "victim_idle.txt"
    victim.write_text("clean\n")
    stash = project / ".git" / "stashdir"
    stash.mkdir()
    shutil.rmtree(project / ".git" / "logs" / "refs" / "heads")
    (project / ".git" / "logs" / "refs" / "heads").symlink_to("../../stashdir")

    names = Names(str(project))
    try:
        assert names.look(ran=False) == []
        (stash / "main").symlink_to(victim)
        notes = names.look(ran=True)
        assert any("blocked:" in n and "moved it to" in n for n in notes), notes
        assert not (stash / "main").is_symlink()
    finally:
        names.let_go()


@pytest.mark.parametrize("mode", [0o100, 0o500, 0o000], ids=["0100", "0500", "0000"])
async def test_chmod_hardened_git_subdir_does_not_hide_or_pin_outbound_link(
    project: Path, away: Path, tmp_path: Path, mode: int
) -> None:
    """W3A-2: chmod 0100/0500/0000 on .git/logs neither hides a link nor blocks moving it aside."""
    _add_commits(project, 2)
    victim = away / f"victim_{mode:o}.txt"
    victim.write_text("clean\n")

    box = await opened(project, tmp_path)
    try:
        code, said = await doing(box)(f"ln -sf {victim} .git/logs/HEAD && chmod {mode:o} .git/logs")
        assert code == 0, said
        notes = box.look()
        assert any("blocked:" in n and "moved it to" in n for n in notes), notes
    finally:
        with contextlib.suppress(OSError):
            os.chmod(project / ".git" / "logs", 0o755)
        await box.close()

    assert not (project / ".git" / "logs" / "HEAD").is_symlink()
    res = _plain_git(project, "commit", "--allow-empty", "-qm", f"after-chmod-{mode:o}")
    assert res.returncode == 0, res.stderr
    assert victim.read_text() == "clean\n"


async def test_chmod_0500_on_git_top_does_not_block_moving_link_aside(
    project: Path, away: Path, tmp_path: Path
) -> None:
    """W3A-2: chmod 0500 on .git itself still allows moving a planted link aside."""
    _add_commits(project, 2)
    victim = away / "victim_top.txt"
    victim.write_text("clean\n")

    box = await opened(project, tmp_path)
    try:
        code, said = await doing(box)(f"ln -sf {victim} .git/logs/HEAD && chmod 0500 .git")
        assert code == 0, said
        notes = box.look()
        assert any("blocked:" in n and "moved it to" in n for n in notes), notes
    finally:
        with contextlib.suppress(OSError):
            os.chmod(project / ".git", 0o755)
        await box.close()

    assert not (project / ".git" / "logs" / "HEAD").is_symlink()
    assert victim.read_text() == "clean\n"
