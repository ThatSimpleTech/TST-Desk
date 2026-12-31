"""A helper of an unattended run works in its parent's container (TD-5506).

Security tests. A delegate child has no unattended loop of its own, and that
once also sent its commands to the host with the user's own environment. No
container runtime is needed here: the runtime is a script that writes down
what it was asked to run and the environment it was given.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_delegate import _parent_dispatcher, _workspace
from tests.test_hooks import _hooked_session, _script
from tests.test_workflow import _parent, _Provider, _runtime, _tasks, _text
from tests.test_worktree import make_repo
from tstd.after_write import run_after_write
from tstd.autonomy import DecisionClass
from tstd.autonomy.classifier import DecisionRequest
from tstd.boundary_config import BoundarySection, CapsSection
from tstd.hooks import HookEntry
from tstd.loop import rebind_config, session_boundary
from tstd.lsp import target_for
from tstd.mock import Script
from tstd.provider import ChatCompletionRequest
from tstd.session import Session
from tstd.tools.delegate import handle_delegate, run_worker_child
from tstd.tools.shell import run_shell, shell_env
from tstd.tools.shell_memory import plan_cap
from tstd.tools.workflow import handle_workflow

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake runtime is a script")

#: The keys a parent's own environment holds, and a helper's shell must not.
SECRETS = {
    "GITHUB_TOKEN": "fake-github-token",
    "AWS_ACCESS_KEY_ID": "fake-aws-id",
    "AWS_SECRET_ACCESS_KEY": "fake-aws-secret",
    "AWS_SESSION_TOKEN": "fake-aws-session",
}

_RUNTIME = """\
import json, os, sys
with open({log!r}, "a") as fh:
    fh.write(json.dumps({{"argv": sys.argv[1:], "env": dict(os.environ)}}) + "\\n")
print("ran in the container")
"""


@pytest.fixture
def host_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)


def _fake_podman(tmp_path: Path) -> Path:
    script = tmp_path / "podman"
    log = str(tmp_path / "runs.jsonl")
    script.write_text(f"#!{sys.executable}\n" + _RUNTIME.format(log=log), encoding="utf-8")
    script.chmod(0o755)
    return script


def _runs(tmp_path: Path) -> list[dict[str, Any]]:
    log = tmp_path / "runs.jsonl"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _bind_mount(run: dict[str, Any]) -> str:
    argv = run["argv"]
    return str(argv[argv.index("--mount") + 1])


def _apart(argv: list[str]) -> tuple[list[str], list[str]]:
    """The container's name, and the rest of what the runtime was started with."""
    return [a for a in argv if a.startswith("--name=")], [
        a for a in argv if not a.startswith("--name=")
    ]


def _assert_clean(run: dict[str, Any]) -> None:
    """Neither the runtime's environment nor its argv holds a key of the parent's."""
    assert not set(SECRETS) & set(run["env"])
    assert not [v for v in SECRETS.values() if v in json.dumps(run)]


def _shell_then_done(command: str) -> Any:
    def answer(request: ChatCompletionRequest) -> Script:
        if any(m.role == "tool" for m in request.messages):
            return _text("Goal: met") if request.messages[-1].role == "user" else _text("Ran it.")
        return Script(
            kind="tool_call", tool_name="shell", tool_arguments=json.dumps({"command": command})
        )

    return answer


def _unattended(ws: Path, runtime: Path, provider: object, **kw: Any) -> Session:
    """An unattended parent, wired as the daemon wires one."""
    dispatcher = _parent_dispatcher(ws)
    parent = _parent(ws, provider, dispatcher=dispatcher, **kw)
    dispatcher.autonomy_fn = lambda: parent.autonomy
    parent.autonomy = True
    parent.config = _runtime(parent).config
    parent.config.autonomy.runtime = str(runtime)
    rebind_config(parent, dispatcher)  # the daemon builds these rules for an unattended run
    return parent


# ── The shell ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["worker", "research"])
async def test_a_helpers_shell_runs_as_its_parents_does(
    tmp_path: Path, host_keys: None, kind: str
) -> None:
    ws = _workspace(tmp_path)
    parent = _unattended(ws, _fake_podman(tmp_path), _Provider(_shell_then_done("touch here")))

    out = await handle_delegate(parent, "run it", kind=kind)
    await run_shell(parent, "touch here")

    assert "Ran it." in str(getattr(out, "text", out))
    assert not (ws / "here").exists()  # nothing ran on this computer
    [childs, parents] = _runs(tmp_path)
    # All but the container's own name (TD-5602).
    own, same = zip(*(_apart(r["argv"]) for r in (parents, childs)), strict=True)
    assert same[0] == same[1]
    assert own[0] != own[1]
    assert childs["env"] == parents["env"]
    assert childs["argv"][:3] == ["run", "--rm", "--network=none"]
    assert _bind_mount(childs) == f"type=bind,src={ws.resolve()},dst=/workspace"
    _assert_clean(childs)


@pytest.mark.parametrize(
    ("command", "runs"),
    [("rm -rf /workspace/build", True), ("echo x > /workspace/AGENTS.md", False)],
)
async def test_a_helpers_commands_are_judged_by_the_containers_paths(
    tmp_path: Path, host_keys: None, command: str, runs: bool
) -> None:
    """TD-5506, through the helper's own dispatcher and not only its rules."""
    ws = _workspace(tmp_path)
    parent = _unattended(ws, _fake_podman(tmp_path), _Provider(_shell_then_done(command)))

    await run_worker_child(parent=parent, task="run it")

    assert len(_runs(tmp_path)) == int(runs)


async def test_the_charters_network_and_memory_cap_reach_the_helper(
    tmp_path: Path, host_keys: None
) -> None:
    ws = _workspace(tmp_path)
    parent = _unattended(ws, _fake_podman(tmp_path), _Provider(_shell_then_done("true")))
    parent.charter = SimpleNamespace(boundary=BoundarySection(network=["api.example.com"]))  # type: ignore[assignment]
    parent.boundary_config.caps = CapsSection(shell_memory_mb=512)

    await run_worker_child(parent=parent, task="run it")

    [run] = _runs(tmp_path)
    assert "--network=none" not in run["argv"] and "--network=host" not in run["argv"]
    assert "--memory=512m" in run["argv"]
    _assert_clean(run)


async def test_a_helper_in_its_own_worktree_gets_a_container_over_that_folder(
    tmp_path: Path, host_keys: None
) -> None:
    repo = make_repo(tmp_path / "repo")
    parent = _unattended(repo, _fake_podman(tmp_path), _Provider(_shell_then_done("true")))
    parent.worktree_folder = tmp_path / "wts"

    await handle_delegate(parent, "run it", worktree=True)

    [run] = _runs(tmp_path)
    assert _bind_mount(run).startswith(f"type=bind,src={(tmp_path / 'wts').resolve()}/")
    _assert_clean(run)


async def test_every_workflow_worker_and_checker_runs_contained(
    tmp_path: Path, host_keys: None
) -> None:
    repo = make_repo(tmp_path / "repo")
    provider = _Provider(_shell_then_done("touch here"))
    parent = _unattended(repo, _fake_podman(tmp_path), provider)
    parent.worktree_folder = tmp_path / "wts"

    await handle_workflow(parent, _tasks("one", "two"))

    runs = _runs(tmp_path)
    # Two workers, and the two reviewers that check them.
    assert len(runs) == 4
    for run in runs:
        assert run["argv"][:2] == ["run", "--rm"]
        _assert_clean(run)
    assert not (repo / "here").exists()


async def test_no_container_means_the_helpers_command_does_not_run(
    tmp_path: Path, host_keys: None
) -> None:
    ws = _workspace(tmp_path)
    seen: list[str] = []

    def answer(request: ChatCompletionRequest) -> Script:
        results = [str(m.content) for m in request.messages if m.role == "tool"]
        seen.extend(results)
        return _text("Could not.") if results else _shell_then_done("touch here")(request)

    parent = _unattended(ws, tmp_path / "no-such-podman", _Provider(answer))

    await run_worker_child(parent=parent, task="run it")

    assert not (ws / "here").exists()
    assert any("Install Podman" in text for text in seen)


async def test_an_attended_sessions_helper_still_runs_on_this_computer(
    tmp_path: Path, host_keys: None
) -> None:
    ws = _workspace(tmp_path)
    command = 'printf "%s" "$GITHUB_TOKEN" > token.txt'
    parent = _unattended(ws, _fake_podman(tmp_path), _Provider(_shell_then_done(command)))
    parent.autonomy = False

    await run_worker_child(parent=parent, task="run it")

    assert _runs(tmp_path) == []
    # As its parent's shell: the user's own variables stay (shell.sanitize_env).
    assert (ws / "token.txt").read_text(encoding="utf-8") == SECRETS["GITHUB_TOKEN"]


# ── Everything else that asks whether the run is unattended ─────────────


def _helper_session(ws: Path) -> Session:
    child = Session(str(ws))
    child.delegate_depth = 1
    child.parent_contained = True
    return child


async def test_a_helper_is_contained_without_a_loop_of_its_own(
    tmp_path: Path, host_keys: None
) -> None:
    helper = _helper_session(tmp_path)
    assert helper.contained and not helper.autonomy
    assert not set(SECRETS) & set(shell_env(helper))
    helper.boundary_config.caps = CapsSection(shell_memory_mb=512)
    cap = await plan_cap(helper, {})
    assert cap is not None and cap.method == "container"
    assert not Session(str(tmp_path)).contained


async def test_a_helpers_writes_start_no_host_command(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    hook = SimpleNamespace(
        name="mark",
        glob="**",
        command=[sys.executable, "-c", f"open({str(marker)!r}, 'w').write('x')", "{file}"],
    )
    helper = _helper_session(tmp_path)
    helper.config = SimpleNamespace(hooks=SimpleNamespace(after_write=[hook]))  # type: ignore[assignment]
    assert await run_after_write(helper, [tmp_path / "a.py"]) == ((), "")
    assert not marker.exists()
    assert await target_for(helper, tmp_path / "a.py") is None


def test_a_helpers_wall_has_no_attended_web_grant(tmp_path: Path) -> None:
    helper = _helper_session(tmp_path)
    assert session_boundary(helper).interactive_web is False
    attended = Session(str(tmp_path))
    assert session_boundary(attended).interactive_web is True


async def test_a_worktree_helpers_hooks_run_in_a_container_over_its_folder(
    tmp_path: Path,
) -> None:
    command = _script(tmp_path, "hook", "print('{}')\n")
    parent = _hooked_session(tmp_path, before_tool=[HookEntry(command=command)])
    parent.autonomy = True
    parent.config = SimpleNamespace(  # type: ignore[assignment]
        autonomy=SimpleNamespace(runtime=str(_fake_podman(tmp_path)), image="alpine")
    )
    tree = tmp_path / "tree"
    tree.mkdir()

    await parent.hooks.in_folder(str(tree)).run("before_tool", {}, tool_name="shell")

    [run] = _runs(tmp_path)
    assert _bind_mount(run) == f"type=bind,src={tree.resolve()},dst=/workspace"


# ── The wall names the container's paths ────────────────────────────────


def _judge(session: Session, command: str) -> tuple[DecisionClass | None, str]:
    from tstd.autonomy import DecisionClassifier

    request = DecisionRequest(tool_name="shell", arguments={"command": command}, is_mutation=True)
    decision = DecisionClassifier(session_boundary(session)).classify(request)
    return decision.decision_class, decision.rule.id if decision.rule is not None else ""


def _unattended_session(ws: Path) -> Session:
    session = Session(str(ws))
    session.autonomy = True
    return session


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /workspace/build",
        "rm -rf /workspace//build/../dist",
        "cp src/a.py /tmp/a.py",
        "cp src/a.py /workspace/src/b.py",
        "chmod +x /tmp/a",
        "rm -rf /tmp/build",
        "find /tmp -name '*.o' -delete",
        "find /workspace -name '*.o' -delete",
        "mv /tmp/a.py ~/a.py",
        "rm -f ~/.cache/x $HOME/y ${HOME}/z",
        "rm -rf $PWD/build ${PWD}/dist",
        "echo x > /tmp/AGENTS.md",
        "echo x > /workspace/src/a.py",
    ],
)
@pytest.mark.parametrize("make", [_unattended_session, _helper_session])
def test_the_containers_own_folders_are_inside(tmp_path: Path, make: Any, command: str) -> None:
    decision_class, rule = _judge(make(tmp_path), command)
    assert decision_class is DecisionClass.B, rule


@pytest.mark.parametrize(
    ("command", "rule"),
    [
        ("echo x > /workspace/AGENTS.md", "shell-steering-write"),
        ("echo x | tee -a /workspace/.tst/rules/a.md", "shell-steering-write"),
        ("echo x > /workspace/src/../AGENTS.md", "shell-steering-write"),
        ("echo x > /tmp/../workspace/AGENTS.md", "shell-steering-write"),
        ("echo x > //workspace/AGENTS.md", "shell-steering-write"),
        # Podman gives the container's user its working folder as a home.
        ("echo x > ~/AGENTS.md", "shell-steering-write"),
        ("echo x > $HOME/AGENTS.md", "shell-steering-write"),
        ("echo x > ${HOME}/AGENTS.md", "shell-steering-write"),
        ("echo x > $PWD/AGENTS.md", "shell-steering-write"),
        ("rm -rf $PWD/../etc", "shell-dangerous"),
        ("echo x > /workspace/.git/hooks/pre-commit", "shell-exec-later-write"),
        ("rm -rf /workspace/../etc", "shell-dangerous"),
        ("rm -rf ../etc", "shell-dangerous"),
        ("rm -rf /tmp/../etc", "shell-dangerous"),
        ("rm -rf /etc", "shell-dangerous"),
        ("rm -rf /workspace-other", "shell-dangerous"),
        ("rm -rf ~other/x", "shell-dangerous"),
        ("find / -delete", "shell-dangerous"),
        # Deleting the workspace itself is dangerous under every name.
        ("rm -rf /workspace", "shell-dangerous"),
        ("rm -rf /workspace/", "shell-dangerous"),
        ("rm -rf /workspace/src/..", "shell-dangerous"),
        ("rm -rf ~", "shell-dangerous"),
        ("sudo rm -rf /workspace/build", "shell-dangerous"),
    ],
)
@pytest.mark.parametrize("make", [_unattended_session, _helper_session])
def test_a_container_path_is_judged_as_the_file_it_is(
    tmp_path: Path, make: Any, command: str, rule: str
) -> None:
    (tmp_path / ".git").mkdir()
    assert _judge(make(tmp_path), command) == (DecisionClass.C, rule)


@pytest.mark.parametrize(
    "command",
    ["rm -rf /workspace/build", "cp src/a.py /tmp/a.py", "chmod +x /tmp/a", "rm -f ~/.cache/x"],
)
def test_an_attended_session_has_no_container_paths(tmp_path: Path, command: str) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    assert _judge(Session(str(ws)), command) == (DecisionClass.C, "shell-dangerous")


@pytest.mark.parametrize("make", [_unattended_session, _helper_session])
def test_a_link_in_the_workspace_is_followed_as_the_container_follows_it(
    tmp_path: Path, make: Any
) -> None:
    (tmp_path / ".tst" / "rules" / "deep").mkdir(parents=True)
    (tmp_path / "relative").symlink_to(Path(".tst") / "rules" / "deep")
    (tmp_path / "inside").symlink_to("/workspace/.tst/rules")
    (tmp_path / "etc").symlink_to("/etc")
    (tmp_path / "loop").symlink_to("loop")
    steering = (DecisionClass.C, "shell-steering-write")
    session = make(tmp_path)
    assert _judge(session, "echo x > /workspace/relative/../a.md") == steering
    assert _judge(session, "echo x > relative/../a.md") == steering
    assert _judge(session, "echo x > inside/a.md") == steering
    assert _judge(session, "rm -rf /workspace/etc/x") == (DecisionClass.C, "shell-dangerous")
    assert _judge(session, "rm -f loop")[0] is DecisionClass.B


def test_the_workspaces_path_on_this_computer_still_counts_as_inside(tmp_path: Path) -> None:
    session = _unattended_session(tmp_path)
    assert _judge(session, f"rm -rf {tmp_path}/build")[0] is DecisionClass.B
    assert _judge(session, f"echo x > {tmp_path}/AGENTS.md")[1] == "shell-steering-write"
