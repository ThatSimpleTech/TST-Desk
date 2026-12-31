"""A newer version's settings in config.yaml (UPGRADE-02, TD-5399).

A key this build does not know in a safety section (shell, sandbox, policy,
remote) or a preset's overrides stays a load error in data this build wrote:
it may be a misspelt off switch (TD-5160). In data a newer version wrote, it
is tolerated, and a safety section runs at its most restrictive setting,
named in the banner and Doctor; an override is ignored and named.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tstd import data_version
from tstd.config import ConfigError, default_config_yaml, load_config
from tstd.data_version import NewerData
from tstd.policy import load_policy


@pytest.fixture(autouse=True)
def _not_newer() -> Iterator[None]:
    data_version.set_read_only(None)
    data_version.set_continued_from(None)
    yield
    data_version.set_read_only(None)
    data_version.set_continued_from(None)


def _config(tmp_path: Path, extra: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(default_config_yaml() + "\n" + extra, encoding="utf-8")
    return path


def _newer() -> None:
    data_version.set_read_only(NewerData(format=1, written_by="0.9.0"))


@pytest.mark.parametrize("section", ["shell", "sandbox", "remote"])
def test_a_typo_in_a_safety_section_stays_an_error_in_our_own_data(
    tmp_path: Path, section: str
) -> None:
    path = _config(tmp_path, "")
    text = path.read_text(encoding="utf-8").replace(
        f"\n{section}:\n", f"\n{section}:\n  enable_x: true\n", 1
    )
    if text == path.read_text(encoding="utf-8"):
        text += f"\n{section}:\n  enable_x: true\n"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def _with(tmp_path: Path, section: str, key: str = "future_switch") -> Path:
    path = _config(tmp_path, "")
    text = path.read_text(encoding="utf-8")
    marker = f"\n{section}:\n"
    if marker in text:
        text = text.replace(marker, f"{marker}  {key}: true\n", 1)
    else:
        text += f"\n{section}:\n  {key}: true\n"
    path.write_text(text, encoding="utf-8")
    return path


def test_shell_closes_when_a_newer_version_wrote_it(tmp_path: Path) -> None:
    _newer()
    config = load_config(_with(tmp_path, "shell"))
    assert config.shell.read_only.enabled is False
    (effect,) = config.fail_closed
    assert "no shell command runs without asking" in effect.lower()
    assert "0.9.0" in effect and "shell.future_switch" in effect


def test_sandbox_closes_when_a_newer_version_wrote_it(tmp_path: Path) -> None:
    _newer()
    path = _with(tmp_path, "sandbox")
    text = path.read_text(encoding="utf-8").replace(
        "  future_switch: true\n",
        "  future_switch: true\n  auto_allow: true\n  network: allowlist\n  on_partial: ask\n",
        1,
    )
    path.write_text(text, encoding="utf-8")
    config = load_config(path)
    # Audit of 0.5.12: its strictest is require, and a partial sandbox refuses.
    assert config.sandbox.default == "require" and config.sandbox.on_partial == "refuse"
    assert config.sandbox.auto_allow is False and config.sandbox.network == "deny"
    (effect,) = config.fail_closed
    assert "closed-off space is required" in effect and "sandbox.future_switch" in effect


def test_remote_closes_when_a_newer_version_wrote_it(tmp_path: Path) -> None:
    _newer()
    path = _with(tmp_path, "remote")
    text = path.read_text(encoding="utf-8").replace('  bind: ""', '  bind: "tailnet"', 1)
    path.write_text(text, encoding="utf-8")
    config = load_config(path)
    assert config.remote.bind == ""
    (effect,) = config.fail_closed
    assert effect.startswith("Remote attach is off because this data was written by TST Desk 0.9.0")


async def test_policy_closes_skip_all_when_a_newer_version_wrote_it(tmp_path: Path) -> None:
    from tstd.daemon import Daemon

    _newer()
    config = load_config(_with(tmp_path, "policy"))
    assert config.policy_closed
    (effect,) = config.fail_closed
    assert "every tool asks for approval" in effect.lower()
    daemon = Daemon(data_dir=tmp_path / "data")
    try:
        daemon.config = config
        daemon.skip_all_approvals = True  # as saved
        assert daemon.skip_all_approvals is False, "closed while the newer key stands"
    finally:
        await daemon._shutdown()


def test_an_override_is_ignored_and_named_only_in_newer_data(tmp_path: Path) -> None:
    import yaml

    from tstd import e2e_ui

    data = tmp_path / "data"
    data.mkdir()
    e2e_ui._seed_config(data)
    path = data / "config.yaml"
    parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
    name = next(iter(parsed["presets"]))
    parsed["presets"][name]["overrides"] = {"future_knob": 1}
    path.write_text(yaml.safe_dump(parsed), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)
    _newer()
    config = load_config(path)
    assert any("overrides.future_knob" in k for k in config.unknown_keys)
    assert config.fail_closed == [], "an override is no safety control"


def test_a_folder_carried_on_with_a_backup_stays_tolerant(tmp_path: Path) -> None:
    data_version.set_continued_from("0.9.0", frozenset({"remote.future_switch"}))
    config = load_config(_with(tmp_path, "remote"))
    assert config.remote.bind == "" and config.fail_closed


def test_a_new_typo_in_a_carried_on_folder_is_an_error_again(tmp_path: Path) -> None:
    # Review of TD-5399: only the newer version's keys stay tolerated.
    data_version.set_continued_from("0.9.0", frozenset({"remote.future_switch"}))
    with pytest.raises(ConfigError):
        load_config(_with(tmp_path, "remote", key="bnid"))


_WORKSPACE_POLICY = """\
policy:
  future_switch: true
  class_c_default: never
  rules:
    - {tool: shell, args: "git push*", effect: never, future_field: x}
    - {tool: fs_write, effect: ask}
    - {tool: shell, args: "npm test*", effect: auto, future_field: x}
    - {tool: shell, args: "ls*", effect: auto}
"""


def test_a_workspaces_rules_close_when_a_newer_version_wrote_them(tmp_path: Path) -> None:
    # TD-5506: a rule's unknown key is an error, but a newer version's must
    # not cost the workspace its ask and never rules. Its auto rules go: the
    # key may be what narrowed them.
    path = tmp_path / ".tst" / "config.yaml"
    path.parent.mkdir()
    path.write_text(_WORKSPACE_POLICY, encoding="utf-8")
    with pytest.raises(ConfigError, match="future_"):
        load_policy(tmp_path)
    _newer()
    policy = load_policy(tmp_path)
    assert policy.class_c_default == "never"
    assert [(r.tool, r.args, r.effect) for r in policy.rules] == [
        ("shell", "git push*", "never"),
        ("fs_write", "**", "ask"),
    ]
    # A wrong value is still an error, whoever wrote it.
    path.write_text(_WORKSPACE_POLICY.replace("effect: ask", "effect: yolo"), encoding="utf-8")
    with pytest.raises(ConfigError, match=r"policy\.rules\.1\.effect"):
        load_policy(tmp_path)


async def test_grok_cannot_be_switched_to_run_unasked_while_policy_is_closed(
    tmp_path: Path,
) -> None:
    import json

    from tstd.daemon import Daemon

    daemon = Daemon(data_dir=tmp_path / "d3")
    try:
        _newer()
        daemon.config = load_config(_with(tmp_path, "policy"))
        data_version.set_read_only(None)  # past the read-only gate, to reach the handler
        reply = json.loads(
            await daemon._handle_message(
                json.dumps({"type": "set_grok_mode", "session_id": "s1", "mode": "yolo"}), None
            )
        )
        assert reply["code"] == "closed_by_newer_data"
    finally:
        await daemon._shutdown()


# ── Review of TD-5399: the closed sections hold at runtime, not just in config ──


def test_a_typo_in_policy_stays_an_error_in_our_own_data(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(_with(tmp_path, "policy"))


def test_a_workspace_cannot_reopen_a_closed_sandbox(tmp_path: Path) -> None:
    from tstd.shell_sandbox import SandboxSection, effective

    _newer()
    config = load_config(_with(tmp_path, "sandbox"))
    loosened = SandboxSection(enabled=False, network="allowlist", auto_allow=True)
    merged = effective(loosened, config.sandbox)
    assert merged.enabled is True and merged.network == "deny" and merged.auto_allow is False


async def _daemon_on(tmp_path: Path, section: str) -> object:
    from tstd.daemon import Daemon

    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "config.yaml").write_text(_with(tmp_path, section).read_text(), encoding="utf-8")
    (data / "data_version.json").write_text(
        '{"format": 1, "written_by": "0.9.0"}', encoding="utf-8"
    )
    return Daemon(data_dir=data)


async def test_remote_attach_stays_off_at_start_and_cannot_be_turned_on(tmp_path: Path) -> None:
    import json

    from tstd.remote_attach import save_remote_attach

    data = tmp_path / "data"
    data.mkdir()
    save_remote_attach(data, True, "tailscale0")  # it was on
    daemon = await _daemon_on(tmp_path, "remote")
    try:
        assert daemon.config.remote.bind == ""  # type: ignore[attr-defined]
        assert daemon.ws_server._bind == ""  # type: ignore[attr-defined]
        state = await daemon._setup_state_event()  # type: ignore[attr-defined]
        assert state.remote_attach_enabled is False
        assert any("Remote attach is off" in e for e in state.config_fail_closed)
        # Read-only refuses the toggle anyway; the handler refuses it too.
        reply = json.loads(
            await daemon._handle_set_remote_attach(  # type: ignore[attr-defined]
                __import__("tstd.protocol", fromlist=["SetRemoteAttach"]).SetRemoteAttach(
                    enabled=True
                )
            )
        )
        assert reply["code"] == "closed_by_newer_data"
    finally:
        await daemon._shutdown()  # type: ignore[attr-defined]


async def test_a_closed_policy_makes_even_an_auto_tool_ask(tmp_path: Path) -> None:
    from tests.test_dispatch import make_registry_and_dispatcher

    _newer()
    config = load_config(_with(tmp_path, "policy"))
    from tstd.policy import PolicyConfig, PolicyRule

    _registry, dispatcher = make_registry_and_dispatcher()
    # A rule that would run it without asking: the auto path being closed.
    dispatcher.policy = PolicyConfig(rules=[PolicyRule(tool="echo", effect="auto")])
    asked: list[str] = []

    from tstd.tools.dispatch import ApprovalOutcome

    async def record(*args: object, **kwargs: object) -> ApprovalOutcome:
        asked.append("echo")
        return ApprovalOutcome(True)

    dispatcher.approval_handler = record  # type: ignore[assignment]
    dispatcher.ask_everything_fn = lambda tool: config.policy_closed
    result = await dispatcher.dispatch("c1", "echo", {"message": "hi"})
    assert asked == ["echo"], "an auto tool asked while policy is closed"
    assert result.status == "success"
    # Open again, the same call runs without asking.
    asked.clear()
    dispatcher.ask_everything_fn = lambda tool: False
    await dispatcher.dispatch("c2", "echo", {"message": "hi"})
    assert asked == []


async def test_a_closed_shell_makes_every_shell_command_ask(tmp_path: Path) -> None:
    _newer()
    config = load_config(_with(tmp_path, "shell"))
    assert config.closed("shell") and not config.policy_closed
    from tstd.daemon import Daemon

    daemon = Daemon(data_dir=tmp_path / "d2")
    try:
        daemon.config = config

        # What the daemon wires into each session's dispatcher.
        def ask(tool: str) -> bool:
            return daemon.config.policy_closed or (
                tool == "shell" and daemon.config.closed("shell")
            )

        assert ask("shell") and not ask("fs_read")
    finally:
        await daemon._shutdown()


def test_a_partial_sandbox_refuses_when_a_newer_version_wrote_the_settings(tmp_path: Path) -> None:
    # Audit of 0.5.12: closed to require, a command a partial sandbox would
    # only partly hold is refused, not asked about.
    from tests.test_sandbox_defaults import PARTIAL
    from tstd.policy import PolicyDecision
    from tstd.shell_sandbox import partial_decision

    _newer()
    config = load_config(_with(tmp_path, "sandbox"))
    got = partial_decision(config.sandbox, PolicyDecision("ask", "", None), PARTIAL)
    assert got is not None and got.effect == "never"
