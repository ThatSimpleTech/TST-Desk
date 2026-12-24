"""A chat's result in a place git ignores, through the daemon (TD-5532)."""

from __future__ import annotations

from pathlib import Path

from tests.test_artifacts import _open, _shutdown
from tests.test_worktree import git, make_repo, on_disk
from tests.test_worktree_daemon import _rows, _send, _turn, _writer, _wt_daemon
from tests.test_worktree_results import commit, put
from tstd.protocol import WorkerJobInfo, WorkerJobs, WorktreeState
from tstd.session import Session
from tstd.worker_restore import restore_workers
from tstd.worktree_session import open_child


async def test_close_names_the_ignored_file_and_brings_it_back(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    daemon = _wt_daemon(tmp_path / "data", provider=_writer("build/flyer.pdf"))
    daemon.skip_all_approvals = True
    sid = await _open(daemon, repo)
    try:
        sess = daemon.session_registry.get(sid)
        assert sess is not None
        root = Path(sess.workspace_path)
        await _turn(daemon, sess, "make a flyer")

        asked = await _send(daemon, {"type": "close_worktree", "session_id": sid})
        assert asked["code"] == "worktree_has_changes"
        assert "1 file git ignores: build/flyer.pdf" in asked["message"]
        assert on_disk(str(root / "build" / "flyer.pdf"))

        merge = {"type": "close_worktree", "session_id": sid, "action": "merge"}
        assert (await _send(daemon, merge))["type"] == "session_list"
        assert (repo / "build" / "flyer.pdf").read_text(encoding="utf-8") == "from the agent\n"
        assert (await _rows(daemon))[sid]["worktree"] is None
        last = [e for e in sess.event_log.all_events if isinstance(e, WorktreeState)][-1]
        assert "Copied what git ignores into the project: build/flyer.pdf." in (last.note or "")
    finally:
        await _shutdown(daemon, sid)


async def test_deleting_the_chat_leaves_an_ignored_result_on_disk(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    daemon = _wt_daemon(tmp_path / "data")
    sid = await _open(daemon, repo)
    try:
        sess = daemon.session_registry.get(sid)
        assert sess is not None and sess.worktree_ready is not None
        await sess.worktree_ready.wait()
        flyer = put(sess.workspace_path, "build/flyer.pdf")
        assert (await _send(daemon, {"type": "delete_session", "session_id": sid}))[
            "type"
        ] == "session_list"
        assert flyer.exists()
    finally:
        await daemon._shutdown()


async def test_a_scheduled_job_keeps_the_copy_its_ignored_result_is_in(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    daemon = _wt_daemon(tmp_path / "data", provider=_writer("build/report.pdf"))
    daemon.skip_all_approvals = True
    try:
        result = await daemon._scheduled_run_turn(repo, "write the report")
        row = (await _rows(daemon))[result.session_id]
        assert row["worktree"] is not None
        assert on_disk(f"{row['worktree']['path']}/build/report.pdf")
    finally:
        await daemon._shutdown()


async def test_a_helper_cut_off_by_a_restart_loses_nothing(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "repo")
    parent = Session(str(repo))
    parent.worktree_folder = tmp_path / "wts"
    jobs = []
    for number, name in enumerate(("one", "two")):
        wt = await open_child(parent, name * 11)
        git(Path(wt.path), "checkout", "-q", "--detach")
        commit(wt.path, "phone.txt", "New phone number")
        if name == "two":
            put(wt.path, "build/flyer.pdf")
        jobs.append(
            WorkerJobInfo(
                worker_id=f"w-{number}",
                label=name,
                kind="worker",
                task="change the phone number",
                state="running",
                started_at=1.0,
                branch=wt.branch,
                worktree_path=wt.path,
            )
        )
    session = Session(str(repo))

    assert await restore_workers(session, [WorkerJobs(session_id="s", workers=jobs, seq=1)]) == 2

    for job in jobs:
        assert "phone.txt" in git(repo, "ls-tree", "--name-only", str(job.branch)).split()
    assert not on_disk(str(jobs[0].worktree_path))
    assert on_disk(f"{jobs[1].worktree_path}/build/flyer.pdf")
    [first, second] = sorted(session.workers.all(), key=lambda j: j.id)
    assert "the folder was removed" in (first.summary or "")
    assert "build/flyer.pdf" in (second.summary or "")
    assert str(jobs[1].worktree_path) in (second.summary or "")
