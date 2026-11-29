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
        "  future_switch: true\n  auto_allow: true\n  network: allowlist\n",
        1,
    )
    path.write_text(text, encoding="utf-8")
    config = load_config(path)
    assert config.sandbox.default == "on"
    assert config.sandbox.auto_allow is False and config.sandbox.network == "deny"
    (effect,) = config.fail_closed
    assert "sandbox is on" in effect and "sandbox.future_switch" in effect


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
    data_version.set_continued_from("0.9.0")
    config = load_config(_with(tmp_path, "remote"))
    assert config.remote.bind == "" and config.fail_closed
