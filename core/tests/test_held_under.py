"""Held stays held under another name (TD-5593, round 4).

A line that visibly starts the script or program of a currently held entry out of another program
joins that held entry and does not run, even where a rule allows the outer program (``python3 *``).
Reading the file stays free, a user rule is otherwise as wide as written, and after Allow or No
nothing of it remains.
"""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

import pytest

from tests.test_asks_at_end import (
    Scripted,
    answer,
    at_end,
    call,
    codes,
    ended,
    listed,
    results,
    run,
    say,
)
from tstd.held_asks import HELD_CODE
from tstd.held_under import ProgramTarget, ScriptTarget, matches_held, started_in
from tstd.policy import PolicyRule


def _make_script(path: Path, body: str) -> Path:
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _matched(held_cmd: str, candidate_cmd: str, cwd: Path) -> list[str]:
    held_targets = started_in(held_cmd, str(cwd), dialects=("posix",))
    cand_targets = started_in(candidate_cmd, str(cwd), dialects=("posix",))
    return matches_held(cand_targets, [(held_cmd, held_targets)])


def test_script_targets_resolve_symlinks_and_runners(tmp_path: Path) -> None:
    script = _make_script(tmp_path / "fetch_rate.sh", "echo 1.25")
    sub = tmp_path / "sub"
    sub.mkdir()
    nested = _make_script(sub / "run.sh", "echo nested")
    link = tmp_path / "alias.sh"
    link.symlink_to(script)

    real = os.path.realpath(script)
    for cmd in (
        "./fetch_rate.sh",
        "sh fetch_rate.sh",
        "bash ./fetch_rate.sh",
        ". ./fetch_rate.sh",
        "source fetch_rate.sh",
        f"{script}",
        "./alias.sh",
        "env ./fetch_rate.sh",
        "env FOO=1 ./fetch_rate.sh",
        "bash -c './fetch_rate.sh'",
        "sh -c 'sh fetch_rate.sh'",
        "python3 -c \"import subprocess; subprocess.run(['./fetch_rate.sh'])\"",
        "python3 -c \"import os; os.system('./fetch_rate.sh')\"",
        "python3 -c \"import subprocess; subprocess.Popen(['sh', 'fetch_rate.sh'])\"",
        "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['./fetch_rate.sh'])\nEOF",
        "echo x | xargs -I{} ./fetch_rate.sh",
        "xargs ./fetch_rate.sh",
        "timeout 5 ./fetch_rate.sh",
        "nice ./fetch_rate.sh",
        "echo $(./fetch_rate.sh)",
    ):
        found = started_in(cmd, str(tmp_path), dialects=("posix",))
        assert any(isinstance(s.target, ScriptTarget) and s.target.path == real for s in found), cmd
        if cmd != "./fetch_rate.sh":
            assert _matched("./fetch_rate.sh", cmd, tmp_path) == ["./fetch_rate.sh"], cmd

    assert _matched("sub/run.sh", "cd sub && ./run.sh", tmp_path) == ["sub/run.sh"]
    assert _matched("cd sub && ./run.sh", "sh sub/run.sh", tmp_path) == ["cd sub && ./run.sh"]
    assert os.path.realpath(nested) in {
        s.target.path
        for s in started_in("cd sub && ./run.sh", str(tmp_path), dialects=("posix",))
        if isinstance(s.target, ScriptTarget)
    }


def test_reading_the_script_never_matches(tmp_path: Path) -> None:
    _make_script(tmp_path / "fetch_rate.sh", "echo 1.25")
    for reader in (
        "cat fetch_rate.sh",
        "head -n 5 ./fetch_rate.sh",
        "grep echo fetch_rate.sh",
        "python3 -c \"print(open('fetch_rate.sh').read())\"",
        "python3 -c \"from pathlib import Path; print(Path('fetch_rate.sh').read_text())\"",
    ):
        assert _matched("./fetch_rate.sh", reader, tmp_path) == [], reader


def test_path_program_matches_same_name_and_first_word_only(tmp_path: Path) -> None:
    for wrapper in (
        "python3 -c \"import subprocess; subprocess.run(['git', 'push', 'origin', 'main'])\"",
        "python3 -c \"import os; os.system('git push origin main')\"",
        "bash -c 'git push origin main'",
        "sh -c 'git -C . push origin main'",
        "env git push origin main",
        "timeout 10 git push origin main",
        "echo main | xargs -I{} git push origin {}",
    ):
        assert _matched("git push origin main", wrapper, tmp_path) == ["git push origin main"], (
            wrapper
        )

    for different in (
        "git status",
        "git log -5",
        "git diff",
        "git commit -m ok",
        "python3 -c \"import subprocess; subprocess.run(['git', 'status'])\"",
        "bash -c 'git log -5'",
        "env git diff",
    ):
        assert _matched("git push origin main", different, tmp_path) == [], different

    git_bin = shutil.which("git")
    if git_bin:
        assert _matched(f"{git_bin} push origin main", f"{git_bin} status", tmp_path) == []
        assert _matched("git push origin main", f"{git_bin} push origin main", tmp_path) == [
            "git push origin main"
        ]
        found = started_in(f"{git_bin} push origin main", str(tmp_path), dialects=("posix",))
        assert [s.target for s in found] == [ProgramTarget("git", "push")]


def test_direct_distinct_calls_stay_separate_entries(tmp_path: Path) -> None:
    _make_script(tmp_path / "send_mail.sh", "echo sent")
    assert _matched("./send_mail.sh a.txt alice", "./send_mail.sh b.txt bob", tmp_path) == []
    assert _matched("git push origin main", "git push origin dev", tmp_path) == []
    # Same runner and script with different args (e.g. an earlier line asked due to $(...))
    # is NOT running the script under another name.
    (tmp_path / "verify.mjs").write_text("console.log('ok')\n", encoding="utf-8")
    assert _matched('node verify.mjs eval "$(cat a.js)"', "node verify.mjs shot", tmp_path) == []


async def test_python_rule_blocks_held_script_and_allows_unheld_and_reads(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "office"
    folder.mkdir()
    _make_script(folder / "fetch_rate.sh", "echo LIVE > ran_fetch.txt")
    _make_script(folder / "other.sh", "echo OK > ran_other.txt")
    (folder / "rate.txt").write_text("1.17\n", encoding="utf-8")
    (folder / "alias.sh").symlink_to(folder / "fetch_rate.sh")

    model = Scripted(
        # Before anything is held, python3 * runs unheld scripts freely.
        run("python3 -c \"import subprocess; subprocess.run(['./other.sh'])\""),
        # Now ./fetch_rate.sh is held (with a free part cat rate.txt beside it).
        run("./fetch_rate.sh && cat rate.txt"),
        # Every way of running fetch_rate.sh under another name joins the held entry.
        run("python3 -c \"import subprocess; subprocess.run(['./fetch_rate.sh'])\""),
        run("python3 -c \"import os; os.system('./fetch_rate.sh')\""),
        run("bash -c './fetch_rate.sh'"),
        run("sh fetch_rate.sh"),
        run("env ./fetch_rate.sh"),
        run("./alias.sh"),
        call(
            "shell",
            command="python3 -c \"import subprocess; subprocess.run(['./fetch_rate.sh'])\"",
            ask_ahead=True,
        ),
        # Reading fetch_rate.sh and running the free part cat rate.txt stay allowed.
        run("cat fetch_rate.sh"),
        run("python3 -c \"print(open('fetch_rate.sh').read())\""),
        run("cat rate.txt"),
        run("python3 -c \"import subprocess; subprocess.run(['cat', 'rate.txt'])\""),
        say("Waiting for your go-ahead."),
    )
    async with at_end(tmp_path / "data", folder, model) as (_, chat):
        chat.policy.rules.append(PolicyRule(tool="shell", args="python3 *", effect="auto"))
        await chat.add_user_message("Get today's rate.")
        await ended(chat)
        assert (folder / "ran_other.txt").read_text(encoding="utf-8").strip() == "OK"
        assert not (folder / "ran_fetch.txt").exists()
        assert codes(chat) == [
            None,  # unheld other.sh ran under python3 *
            HELD_CODE,  # ./fetch_rate.sh && cat rate.txt
            HELD_CODE,  # python3 subprocess
            HELD_CODE,  # python3 os.system
            HELD_CODE,  # bash -c
            HELD_CODE,  # sh fetch_rate.sh
            HELD_CODE,  # env
            HELD_CODE,  # symlink
            HELD_CODE,  # ask_ahead on python3 wrapper
            None,  # cat fetch_rate.sh
            None,  # python3 open().read()
            None,  # cat rate.txt
            None,  # python3 subprocess cat rate.txt
        ]
        # Only ONE entry on the waiting list: all wrappers joined it.
        assert [a.arguments["command"] for a in listed(chat)] == ["./fetch_rate.sh && cat rate.txt"]


@pytest.mark.parametrize("decision", ["allow", "deny"])
async def test_after_yes_or_no_nothing_of_held_under_remains(tmp_path: Path, decision: str) -> None:
    folder = tmp_path / "office"
    folder.mkdir()
    _make_script(folder / "fetch_rate.sh", "echo RAN >> ran.txt")
    py_run = "python3 -c \"import subprocess; subprocess.run(['./fetch_rate.sh'])\""
    model = Scripted(
        run("./fetch_rate.sh"),
        run(py_run),
        say("Waiting."),
        run(py_run),
        say("Done."),
        run(py_run),
        say("After turn."),
    )
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        chat.policy.rules.append(PolicyRule(tool="shell", args="python3 *", effect="auto"))
        await chat.add_user_message("Run fetch_rate.sh.")
        await ended(chat)
        assert not (folder / "ran.txt").exists()
        assert codes(chat) == [HELD_CODE, HELD_CODE]
        [entry] = listed(chat)
        await answer(d, chat, **{decision: [entry.id]})
        await ended(chat, 2)
        if decision == "allow":
            assert codes(chat) == [HELD_CODE, HELD_CODE, None]
            assert (folder / "ran.txt").read_text(encoding="utf-8") == "RAN\n"
        else:
            # W5A-3: in the answer turn itself, the user's No still blocks inline wrappers
            # (approval_denied, not held_under); on the next user turn nothing remains.
            assert codes(chat) == [HELD_CODE, HELD_CODE, "approval_denied"]
            assert not (folder / "ran.txt").exists()
            await chat.add_user_message("Run it after all.")
            await ended(chat, 3)
            assert codes(chat) == [HELD_CODE, HELD_CODE, "approval_denied", None]
            assert (folder / "ran.txt").read_text(encoding="utf-8") == "RAN\n"


async def test_git_push_held_under_python_leaves_git_status_free(tmp_path: Path) -> None:
    folder = tmp_path / "repo"
    folder.mkdir()
    model = Scripted(
        run("git push origin main"),
        run("python3 -c \"import subprocess; subprocess.run(['git', 'push', 'origin', 'main'])\""),
        run("python3 -c \"import subprocess; subprocess.run(['git', 'status'])\""),
        say("Push waits."),
    )
    async with at_end(tmp_path / "data", folder, model) as (_, chat):
        chat.policy.rules.append(PolicyRule(tool="shell", args="python3 *", effect="auto"))
        await chat.add_user_message("Push to origin.")
        await ended(chat)
        assert codes(chat) == [HELD_CODE, HELD_CODE, None]
        assert [a.arguments["command"] for a in listed(chat)] == ["git push origin main"]


async def test_never_rule_still_returns_policy_denied_not_ask_held(tmp_path: Path) -> None:
    folder = tmp_path / "office"
    folder.mkdir()
    _make_script(folder / "fetch_rate.sh", "echo 1.25")
    model = Scripted(
        run("./fetch_rate.sh"),
        run("bash -c './fetch_rate.sh'"),
        say("Stopped."),
    )
    async with at_end(tmp_path / "data", folder, model) as (_, chat):
        chat.policy.rules.append(PolicyRule(tool="shell", args="bash -c *", effect="never"))
        await chat.add_user_message("Run it.")
        await ended(chat)
        assert codes(chat) == [HELD_CODE, "policy_denied"]
        assert "Refused by policy" in results(chat)[-1].output


async def test_delegate_helper_cannot_bypass_held_entry_via_python(tmp_path: Path) -> None:
    folder = tmp_path / "office"
    folder.mkdir()
    _make_script(folder / "fetch_rate.sh", "echo RAN > ran.txt")
    py_run = "python3 -c \"import subprocess; subprocess.run(['./fetch_rate.sh'])\""
    helper = (run(py_run), say("It was held."))
    model = Scripted(
        run("./fetch_rate.sh"),
        call("delegate", task="HELPER: run fetch_rate"),
        say("Waiting."),
        helper=helper,
    )
    async with at_end(tmp_path / "data", folder, model) as (_, chat):
        chat.policy.rules.extend(
            [
                PolicyRule(tool="delegate", effect="auto"),
                PolicyRule(tool="shell", args="python3 *", effect="auto"),
            ]
        )
        await chat.add_user_message("Fetch the rate.")
        await ended(chat)
        assert not (folder / "ran.txt").exists()
        assert codes(chat) == [HELD_CODE, HELD_CODE, None]
        assert [a.arguments["command"] for a in listed(chat)] == ["./fetch_rate.sh"]


def test_script_runner_flags_python_m_stdin_redirect_and_env_u_s_match_held(tmp_path: Path) -> None:
    """W3A-5: node/perl flags & --, python3 -m, stdin redirection, and env -u -S match held."""
    (tmp_path / "job.js").write_text("console.log('js')\n", encoding="utf-8")
    (tmp_path / "job.pl").write_text("print 1;\n", encoding="utf-8")
    (tmp_path / "job.py").write_text("print('py')\n", encoding="utf-8")
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__main__.py").write_text("print('pkg')\n", encoding="utf-8")
    _make_script(tmp_path / "job.sh", "echo sh")

    for held_cmd, bypass in [
        ("./job.js", "node -- ./job.js"),
        ("./job.js", "node --no-warnings ./job.js"),
        ("./job.js", "node -r ./job.js -e ''"),
        ("./job.js", "node < ./job.js"),
        ("./job.pl", "perl -w ./job.pl"),
        ("./job.pl", "perl -- ./job.pl"),
        ("./job.py", "python3 -m job"),
        ("./job.py", "python3 -u -m job"),
        ("./job.py", "python3 < ./job.py"),
        ("./pkg/__main__.py", "python3 -m pkg"),
        ("./job.sh", "sh < ./job.sh"),
        ("./job.sh", "bash 0<./job.sh"),
        ("./job.sh", "< ./job.sh sh"),
        ("./job.sh", "env -u FOO -S './job.sh'"),
    ]:
        assert _matched(held_cmd, bypass, tmp_path) == [held_cmd], (held_cmd, bypass)


async def test_joins_held_respects_ask_everything_and_before_tool_hooks(tmp_path: Path) -> None:
    """Read-not-shown #2: a script held by ask_everything_fn or a before_tool hook stays held."""
    from tstd.autonomy.classifier import Boundary, DecisionClassifier
    from tstd.hooks import HookEntry, HookRunner, HooksConfig
    from tstd.policy import PolicyConfig
    from tstd.session import Session
    from tstd.tools.boundary import PathGuard
    from tstd.tools.dispatch import ToolDispatcher
    from tstd.tools.registry import create_registry
    from tstd.tools.shell import run_shell

    class _AsyncClassifier:
        def __init__(self, inner: DecisionClassifier) -> None:
            self._inner = inner

        async def classify(self, req: object) -> object:
            return self._inner.classify(req)  # type: ignore[arg-type]

        def plan_mode_refuses(self, req: object) -> bool:
            return False

    folder = tmp_path / "office"
    folder.mkdir()
    _make_script(folder / "job.sh", "echo RAN > ran.txt")

    def make_disp(sess: Session) -> ToolDispatcher:
        disp = ToolDispatcher(
            create_registry(),
            classifier=_AsyncClassifier(DecisionClassifier(Boundary(workspace_root=folder))),  # type: ignore[arg-type]
            path_guard=PathGuard(Boundary(workspace_root=folder)),
            policy=PolicyConfig(
                rules=[
                    PolicyRule(tool="shell", args="./job.sh*", effect="auto"),
                    PolicyRule(tool="shell", args="python3 *", effect="auto"),
                ]
            ),
            approval_handler=sess.request_approval,
            workspace=folder,
        )
        disp.register_handler("shell", run_shell)
        disp.asks_at_end_fn = lambda: sess.asks_at_end
        disp.held_asks_fn = lambda: sess.asks
        disp.answers = sess.asks
        return disp

    # 1) Held because of ask_everything_fn (even though policy has auto for ./job.sh*).
    s1 = Session(str(folder))
    s1.permissions = "at_end"
    d1 = make_disp(s1)
    d1.ask_everything_fn = lambda _name: True
    r1 = await d1.dispatch("c1", "shell", {"command": "./job.sh"}, s1)
    assert r1.error_code == HELD_CODE
    # Now turn ask_everything off for python3? No, keep ask_everything True for ./job.sh only:
    d1.ask_everything_fn = lambda name: name == "shell"
    # Candidate that wraps ./job.sh must join the held entry (and NOT create a second entry).
    r2 = await d1.dispatch(
        "c2",
        "shell",
        {"command": "python3 -c \"import subprocess; subprocess.run(['./job.sh'])\""},
        s1,
    )
    assert r2.error_code == HELD_CODE
    assert len(s1.asks.waiting) == 1
    assert not (folder / "ran.txt").exists()

    # 2) Held because of a before_tool hook asking on ./job.sh (while policy allows both).
    s2 = Session(str(folder))
    s2.permissions = "at_end"
    hook_cmd = (
        'python3 -c "import json, sys; d=json.load(sys.stdin); '
        "print(json.dumps({'decision': 'ask', 'reason': 'hook check'}) "
        "if d.get('tool', {}).get('arguments', {}).get('command') == './job.sh' else '{}')\""
    )
    runner = HookRunner(s2)
    runner.user = HooksConfig(
        before_tool=[HookEntry(name="ask_job", command=hook_cmd, tools=["shell"])]
    )
    s2.hooks = runner
    d2 = make_disp(s2)
    h1 = await d2.dispatch("h1", "shell", {"command": "./job.sh"}, s2)
    assert h1.error_code == HELD_CODE
    h2 = await d2.dispatch(
        "h2",
        "shell",
        {"command": "python3 -c \"import subprocess; subprocess.run(['./job.sh'])\""},
        s2,
    )
    assert h2.error_code == HELD_CODE
    assert not (folder / "ran.txt").exists()
