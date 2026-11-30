"""The machine-level policy file (TD-5419): who may own it, what it says, what it does."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tstd import config as config_module
from tstd import managed_policy
from tstd.config import config_from_data, default_config_yaml
from tstd.managed_policy import judge_posix, parse_policy, read_policy

WHERE = Path("/etc/tst-desk/policy.yaml")


def _policy(text: str) -> managed_policy.ManagedPolicy:
    return parse_policy(text, WHERE)


# ── Who may own it ─────────────────────────────────────────────────────


def test_no_file_is_no_policy(tmp_path: Path) -> None:
    assert read_policy(tmp_path / "policy.yaml").state == "none"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ownership")
def test_a_file_this_user_owns_is_ignored_and_says_why(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root owns every file it makes")
    path = tmp_path / "policy.yaml"
    path.write_text("lock:\n  sandbox.default: require\n", encoding="utf-8")
    policy = read_policy(path)
    assert policy.state == "ignored"
    assert f"owned by user {os.geteuid()}, not root" in policy.reason
    assert policy.lock == {}, "an ignored file pins nothing"


def test_the_posix_rule() -> None:
    root_only = stat.S_IFREG | 0o644
    assert judge_posix(link_owner=None, regular=True, owner=0, mode=root_only, writable=False) == ""
    cases: list[tuple[dict[str, Any], str]] = [
        ({"owner": 1000}, "owned by user 1000"),
        ({"mode": stat.S_IFREG | 0o664}, "other than root"),
        ({"mode": stat.S_IFREG | 0o646}, "other than root"),
        ({"writable": True}, "this user can change it"),
        ({"link_owner": 1000}, "a link owned by user 1000"),
        ({"regular": False}, "not a regular file"),
    ]
    for change, reason in cases:
        args: dict[str, Any] = {
            "link_owner": None,
            "regular": True,
            "owner": 0,
            "mode": root_only,
            "writable": False,
        }
        args.update(change)
        assert reason in judge_posix(**args), change
    assert judge_posix(link_owner=0, regular=True, owner=0, mode=root_only, writable=False) == ""


# ── What it says ───────────────────────────────────────────────────────


def test_a_policy_reads_its_three_sections() -> None:
    policy = _policy(
        "lock:\n  sandbox.default: require\n  policy.skip_all: false\n"
        "allow:\n  model_hosts: [API.Example.com]\n  mcp_servers: [github]\n"
        "updates:\n  automatic: false\n  channel_pin: '0.5.x'\n"
    )
    assert policy.active
    assert policy.lock == {"sandbox.default": "require", "policy.skip_all": False}
    assert policy.allow.model_hosts == ["api.example.com"]
    assert policy.allow.mcp_servers == ["github"]
    assert policy.allow.workspace_roots is None, "left out: not restricted"
    assert policy.updates.automatic is False and policy.updates.channel_pin == "0.5"
    assert policy.locks("sandbox.default") and not policy.locks("sandbox.network")


@pytest.mark.parametrize(
    ("text", "line", "words"),
    [
        ("lock:\n  sandbox.default: require\n bad: [\n", 3, ""),
        ("lock: {}\nallowed:\n  mcp_servers: []\n", 2, "allowed"),
        ("lock:\n  sandbox.default: require\n  sandbox.nonsense: 1\n", 3, "sandbox.nonsense"),
        ("lock:\n  sandbox.default: sometimes\n", 2, "sandbox.default"),
        ("lock:\n  policy.skip_all: maybe\n", 2, "true or false"),
        ("allow:\n  model_hosts:\n    - https://api.example.com\n", 3, "not a host name"),
        ("updates:\n  channel_pin: 0.5\n", 2, "channel_pin"),
        ("- a list\n", 1, "mapping"),
    ],
)
def test_a_file_that_does_not_parse_names_its_line(text: str, line: int, words: str) -> None:
    policy = _policy(text)
    assert policy.broken
    assert policy.line == line, policy
    assert words in policy.reason


def test_updates_follow_their_own_lines_whatever_else_is_wrong() -> None:
    """The updater reads only the updates block's lines (managed_scan); so
    does the daemon, so both agree on any file (review rounds 3 and 4)."""
    policy = _policy("lock:\n  sandbox.nonsense: 1\nupdates:\n  automatic: true\n")
    assert policy.broken and policy.updates_readable
    assert policy.effective_updates().automatic is True
    yaml_broken = _policy("lock: [1]\nupdates:\n  automatic: true\n")
    assert yaml_broken.broken and yaml_broken.effective_updates().automatic is True
    unreadable = _policy("updates:\n  automatic: sometimes\n")
    assert not unreadable.updates_readable
    assert unreadable.effective_updates().automatic is False


def test_a_broken_file_allows_nothing() -> None:
    allow = _policy("lock: [").effective_allow()
    assert allow.mcp_servers == [] and allow.model_hosts == [] and allow.workspace_roots == []


# ── What it does to config ─────────────────────────────────────────────


def _shipped() -> dict[str, Any]:
    data = yaml.safe_load(default_config_yaml())
    assert isinstance(data, dict)
    return data


def _with(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(config_module, "read_policy", lambda: _policy(text))


def test_a_lock_wins_over_the_file_and_names_what_it_overrode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with(monkeypatch, "lock:\n  sandbox.default: require\n  remote.bind: ''\n")
    data = _shipped()
    data["sandbox"]["default"] = "on"
    config = config_from_data(data, Path("config.yaml"))
    assert config.sandbox.default == "require"
    assert config.remote.bind == ""
    assert config.managed_overrides == ["sandbox.default"], "remote.bind was the file's own"
    assert data["sandbox"]["default"] == "on", "the person's file is not changed"


def test_no_policy_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    data = _shipped()
    data["sandbox"]["default"] = "on"
    config = config_from_data(data, Path("config.yaml"))
    assert config.sandbox.default == "on"
    assert config.managed.state == "none" and not config.policy_closed


def test_a_broken_file_closes_every_strict_section(monkeypatch: pytest.MonkeyPatch) -> None:
    _with(monkeypatch, "lock:\n  sandbox.default: require\n bad: [\n")
    config = config_from_data(_shipped(), Path("config.yaml"))
    for section in ("shell", "sandbox", "remote", "policy"):
        assert config.closed(section), section
    assert config.policy_closed
    assert config.sandbox.default == "require" and config.remote.bind == ""
    assert not config.shell.read_only.enabled
    assert config.managed_closed, "the window and Doctor say why"
    assert all(str(WHERE) in s and "line 3" in s for s in config.managed_closed)
    assert not config.fail_closed, "not a newer version's data"


def test_skip_all_is_not_written_into_config(monkeypatch: pytest.MonkeyPatch) -> None:
    _with(monkeypatch, "lock:\n  policy.skip_all: false\n")
    config = config_from_data(_shipped(), Path("config.yaml"))
    assert config.managed.lock == {"policy.skip_all": False}
    assert config.managed_overrides == []


def test_tests_never_see_this_computers_policy() -> None:
    assert not managed_policy.machine_policy_path().exists()


# ── Review of TD-5419, round 1 ─────────────────────────────────────────


def test_a_key_inside_a_named_entry_can_be_pinned() -> None:
    """Round 1: presets.<name>.<key> was always "broken" against the shipped file."""
    assert _policy("lock:\n  presets.corp.brain_every_message: true\n").active
    assert _policy("lock:\n  credentials.corp.base_url: https://models.example\n").active
    bad = _policy("lock:\n  presets.corp.nonsense: 1\n")
    assert bad.broken and "presets.corp.nonsense" in bad.reason
    wrong = _policy("lock:\n  presets.corp.brain_every_message: maybe\n")
    assert wrong.broken and wrong.line == 2


def test_a_lock_that_does_not_fit_the_persons_file_fails_closed_and_still_loads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A preset the person does not have: pinning a key in it cannot validate.
    _with(monkeypatch, "lock:\n  presets.corp.brain_every_message: true\n")
    config = config_from_data(_shipped(), Path("config.yaml"))
    assert config.managed.broken and "do not fit" in config.managed.reason
    assert config.policy_closed and "corp" not in config.presets


def test_a_section_lock_is_read_through(monkeypatch: pytest.MonkeyPatch) -> None:
    policy = _policy("lock:\n  remote: {bind: ''}\n")
    assert policy.active and policy.pinned("remote.bind") == (True, "")
    assert policy.pinned("remote.port") == (False, None)


def test_skip_all_can_be_pinned_as_a_section_too(monkeypatch: pytest.MonkeyPatch) -> None:
    policy = _policy("lock:\n  policy: {skip_all: false}\n")
    assert policy.active and policy.pinned("policy.skip_all") == (True, False)
    assert _policy("lock:\n  policy: {rules: []}\n").broken
    _with(monkeypatch, "lock:\n  policy: {skip_all: false}\n")
    config = config_from_data(_shipped(), Path("config.yaml"))
    assert config.managed.active, "not written into config.yaml as a section"


def test_updates_null_is_unset_as_the_updater_reads_it() -> None:
    policy = _policy("updates: null\n")
    assert policy.active and policy.updates.automatic is None


def test_a_file_broken_only_by_a_lock_does_not_claim_updates_are_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with(monkeypatch, "lock:\n  nope.key: 1\n")
    config = config_from_data(_shipped(), Path("config.yaml"))
    assert config.managed.broken and config.managed.updates_readable
    assert config.managed.effective_updates().automatic is None
    assert not any("updates" in s for s in config.managed_closed)


def test_services_on_hosts_not_allowed_are_turned_off(monkeypatch: pytest.MonkeyPatch) -> None:
    _with(monkeypatch, "allow:\n  model_hosts: [models.corp.example]\n")
    data = _shipped()
    data["embeddings"] = {**data.get("embeddings", {}), "enabled": True}
    data["embeddings"]["base_url"] = "https://embed.other.example/v1"
    data["embeddings"].setdefault("model", "e")
    config = config_from_data(data, Path("config.yaml"))
    assert not config.embeddings.enabled
    assert any("Embeddings are off" in s for s in config.managed_refused)


# ── Review of TD-5419, round 2 ─────────────────────────────────────────


@pytest.mark.parametrize("section", ["false", "0", "''", "[]"])
def test_a_falsy_updates_section_is_broken_for_updates_as_the_updater_reads_it(
    section: str,
) -> None:
    policy = _policy(f"updates: {section}\n")
    assert policy.broken and not policy.updates_readable
    assert policy.effective_updates().automatic is False


def test_automatic_takes_the_updaters_spellings_only() -> None:
    for spelled, value in (("yes", True), ("'off'", False), ("'T'", True)):
        assert _policy(f"updates:\n  automatic: {spelled}\n").updates.automatic is value
    assert _policy("updates:\n  automatic: 1.0\n").broken
    assert _policy("updates:\n  channel_pin: '²'\n").broken


def test_speech_voice_and_grounding_off_a_listed_host_are_turned_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with(monkeypatch, "allow:\n  model_hosts: [models.corp.example]\n")
    data = _shipped()
    data["speech"] = {**data.get("speech", {}), "enabled": True}
    data["speech"]["base_url"] = "https://speech.other.example/v1"
    data["voice"] = {**data.get("voice", {}), "base_url": "https://voice.other.example/v1"}
    data["computer_use"] = data.get("computer_use", {})
    data["computer_use"]["grounding"] = {
        **data["computer_use"].get("grounding", {}),
        # Grounding is loopback only; 127.0.0.1 is not on this list either.
        "base_url": "http://127.0.0.1:9000/v1",
    }
    config = config_from_data(data, Path("config.yaml"))
    assert not config.speech.enabled
    assert config.voice.base_url == ""
    assert config.computer_use.grounding.base_url == ""
    assert len(config.managed_refused) == 3


# ── Review of TD-5419, round 3 ─────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        "lock:\n  sandbox.default: 2024-13-45\n",  # a date YAML 1.1 cannot build
        "lock:\n  x: !!bool maybe\n",
        "lock:\n  x: !!int abc\n",
        "a:\n" + "  - [" * 3000,
    ],
)
def test_nothing_the_reader_throws_stops_the_load(text: str) -> None:
    assert _policy(text).broken


@pytest.mark.parametrize(
    ("text", "readable", "automatic"),
    [
        ("updates:\n  automatic: 0o1\n", False, False),
        ("updates:\n  automatic: 0b1\n", False, False),
        ("updates:\n  automatic: 1\n", False, False),
        ("updates:\n  automatic: !!bool no\n", False, False),
        ("updates: {automatic: true}\n---\nlock: {}\n", False, False),
        ("lock:\n  1: x\nupdates:\n  automatic: false\n", True, False),
        ("lock:\n  ? [a]\n  : 1\n", True, None),
        ("lock:\n  sandbox.default: 2024-13-45\nupdates:\n  automatic: true\n", True, True),
    ],
)
def test_odd_files_read_as_the_updater_reads_them(
    text: str, readable: bool, automatic: bool | None
) -> None:
    """Round 3: the Rust updater's tests pin the same files (managed_tests.rs)."""
    policy = _policy(text)
    assert policy.broken and policy.updates_readable is readable
    assert policy.effective_updates().automatic is automatic


def test_a_plain_yes_and_a_quoted_pin_still_read() -> None:
    policy = _policy("updates:\n  automatic: yes\n  channel_pin: '0.5'\n")
    assert policy.active and policy.updates.automatic is True
    assert policy.updates.channel_pin == "0.5"


def test_an_unquoted_pin_turns_updates_off_on_both_sides() -> None:
    policy = _policy("updates:\n  channel_pin: 09\n")
    assert not policy.updates_readable and policy.effective_updates().automatic is False


def test_a_network_lock_the_updater_would_read_otherwise_breaks_the_file() -> None:
    ok = _policy('lock:\n  network.proxy: "http://proxy.example:8080"\n')
    assert ok.active and ok.scan.network == {"proxy": "http://proxy.example:8080"}
    flow = _policy('lock: {network.proxy: "http://proxy.example:8080"}\n')
    assert flow.broken and "plain line" in flow.reason


# ── Review of TD-5419, round 5 ─────────────────────────────────────────


def test_a_section_lock_pins_only_the_keys_it_names(monkeypatch: pytest.MonkeyPatch) -> None:
    _with(monkeypatch, "lock:\n  network:\n    ca_file: /etc/corp/root.pem\n")
    data = _shipped()
    data["network"] = {"proxy": "http://mine.example:3128"}
    config = config_from_data(data, Path("config.yaml"))
    assert config.network.ca_file == "/etc/corp/root.pem"
    assert config.network.proxy == "http://mine.example:3128", "as the updater keeps it"


def test_network_pins_apply_even_when_the_rest_is_broken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with(monkeypatch, 'later: 1\nlock:\n  network.proxy: "http://corp.example:8080"\n')
    config = config_from_data(_shipped(), Path("config.yaml"))
    assert config.managed.broken
    assert config.network.proxy == "http://corp.example:8080", "the updater applies it too"


def test_an_empty_pin_is_none_on_both_sides(monkeypatch: pytest.MonkeyPatch) -> None:
    _with(monkeypatch, 'lock:\n  network.proxy: ""\n')
    data = _shipped()
    data["network"] = {"proxy": "http://mine.example:3128"}
    config = config_from_data(data, Path("config.yaml"))
    assert config.managed.active and config.network.proxy is None


def test_a_lone_carriage_return_is_read_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "policy.yaml"
    path.write_bytes(b"# note\rupdates:\r  automatic: false\r")
    monkeypatch.setattr(managed_policy, "untrusted_reason", lambda p: "")
    policy = read_policy(path)
    # Not translated to a newline (round 5); a break YAML knows but this rule
    # does not makes the lines unreadable, closed, on both sides (round 7).
    assert policy.effective_updates().automatic is False


# ── Review of TD-5419, round 6 ─────────────────────────────────────────


def test_a_lock_that_does_not_fit_keeps_the_valid_network_pins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with(
        monkeypatch,
        'lock:\n  network.proxy: "http://corp.example:8080"\n'
        "  presets.foo.brain_every_message: true\n",
    )
    data = _shipped()
    data["network"] = {"proxy": "http://mine.example:3128"}
    config = config_from_data(data, Path("config.yaml"))
    assert config.managed.broken
    assert config.network.proxy == "http://corp.example:8080", "as the updater applies it"


def test_an_empty_policy_section_pins_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _with(monkeypatch, "lock:\n  policy: {}\n")
    assert config_from_data(_shipped(), Path("config.yaml")).managed.active


def test_a_map_valued_key_is_pinned_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    policy = _policy("lock:\n  mcp.servers.corp.env: {A: '1', MY.VAR: '2'}\n")
    assert policy.active
    assert policy.leaves() == {"mcp.servers.corp.env": {"A": "1", "MY.VAR": "2"}}
    section = _policy(
        "lock:\n  remote: {bind: ''}\n  presets: {corp: {brain_every_message: true}}\n"
    )
    assert set(section.leaves()) == {"remote.bind", "presets.corp.brain_every_message"}


# ── Review of TD-5419, round 7 ─────────────────────────────────────────


def test_an_empty_network_lock_pins_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """As in the updater: network pins come from the line scan only."""
    _with(monkeypatch, "lock:\n  network: {}\n")
    data = _shipped()
    data["network"] = {"proxy": "http://mine.example:3128"}
    config = config_from_data(data, Path("config.yaml"))
    assert config.managed.active and config.network.proxy == "http://mine.example:3128"


def test_a_file_with_another_line_break_fails_closed() -> None:
    policy = _policy("lock: {}\rupdates:\r  automatic: false\r")
    assert policy.effective_updates().automatic is False
    assert policy.broken, "its network lines cannot be read either"
