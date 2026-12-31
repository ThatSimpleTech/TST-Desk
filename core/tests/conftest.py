"""Suite-wide isolation from the developer's machine.

``load_config()`` with no path reads ``user_data_dir()/config.yaml``. On CI
that is the shipped default, created on first use; on a developer's Mac it
is whatever the app last saved — an ``engine.kind`` of ``grok`` sends every
daemon test to the real Grok CLI instead of the mock provider. Redirect
``HOME`` to a throwaway per-test directory, the idiom
``test_local_preset_paths._install_config`` already uses, so a local run
sees what CI sees and never rewrites the developer's own files. A module
that redirects ``HOME`` itself still wins: its fixtures run after this one.

The application ping (TD-1716) is a liveness frame, not a reply. A loaded
suite can stall a settings-wire test past 15s, and ``await ws.recv()`` then
returns ``ping`` instead of the ack. Production clients skip it. Tests that
are not about the cadence should not see it either.
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.catalog_helpers import catalog_config_yaml
from tstd import model_vision
from tstd.config import ModelConfig, cached_config
from tstd.context import calibration as calibration_module
from tstd.context.calibration import CalibrationKey, CalibrationStore
from tstd.context.embeddings import EmbeddingsClient
from tstd.keychain import KeychainUnavailable
from tstd.logging import LINUX_DATA_DIR_NAME, LINUX_LEGACY_DATA_DIR_NAME, user_data_dir
from tstd.tools.web_page import PAGE_CACHE

_KEEP_REAL_PING_INTERVAL = {
    "test_default_interval_leaves_room_for_a_missed_frame",
}

# test_embeddings owns from_config against the shipped sidecar URL.
_KEEP_EMBEDDINGS_FROM_CONFIG = {
    "test_embeddings",
    "test_embeddings_opt_in",
}


def _real_user_data_dirs() -> tuple[Path, ...]:
    """The developer's own data folders, worked out with no side effect (TD-5013).

    On Linux ``user_data_dir()`` renames a leftover reverse-DNS folder to
    ``tst-desk``, so calling it here would change the real data area
    just by collecting the suite. Both Linux names are guarded instead.
    The macOS and Windows branches only build a path.
    """
    if sys.platform in ("darwin", "win32"):
        return (user_data_dir(),)
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return (base / LINUX_DATA_DIR_NAME, base / LINUX_LEGACY_DATA_DIR_NAME)


# Read at import, before any fixture moves HOME. Nothing in the suite may
# persist into these (TD-5013).
_REAL_USER_DATA_DIRS = tuple(d.resolve() for d in _real_user_data_dirs())


@pytest.fixture(scope="session")
def _seeded_config(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The shipped config with the test catalog spliced over ``presets: {}``."""
    path = tmp_path_factory.mktemp("seed") / "config.yaml"
    path.write_text(catalog_config_yaml(), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _folder_trust_gate(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """A daemon binds the folder trust gate (SECUX2-01) only in tests marked ``folder_trust``.

    Every other test's workspace AGENTS.md, rules, skills and workers load as
    they did, and no gate a daemon bound outlives its test.
    """
    import tstd.folder_trust as folder_trust

    if request.node.get_closest_marker("folder_trust") is None:
        monkeypatch.setattr("tstd.daemon.bind_folder_trust", lambda _store: None)
    yield
    folder_trust.bind(None)


@pytest.fixture(autouse=True)
def _no_browser_of_this_computer(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only tests marked ``real_browser`` find the Chrome of this computer (TD-5591).

    Every other test's model would be offered the browser tools on a
    computer that has one, and not on another.
    """
    if request.node.get_closest_marker("real_browser") is None:
        from tstd.browser.chrome_find import Found

        monkeypatch.setattr(
            "tstd.browser.chrome.find_browser", lambda _program="": Found(why="none in tests")
        )


@pytest.fixture(autouse=True)
def _no_open_undo_stores() -> Iterator[None]:
    """A store that a test's chat opened (TD-5585) lets go of its files with the test."""
    yield
    import tstd.undo_store as undo_store

    for data_dir in {home for home, _ in undo_store._stores}:
        undo_store.close_all(data_dir)


@pytest.fixture(autouse=True)
def _no_spaces_of_other_tests() -> Iterator[None]:
    """git has walls outside where a test opened a closed-off space (TD-5592), in that test."""
    yield
    from tstd.sandbox import git_outside

    git_outside._projects.clear()
    git_outside._shared.clear()


@pytest.fixture(autouse=True)
def _known_secrets() -> Iterator[None]:
    """A key that a test saved is known only in that test (TD-5571).

    Nothing is ever unregistered in the app, so a made-up key such as
    "a-test-value" made every later test hold back a lone "a" as its possible
    beginning.
    """
    import tstd.logging as tstd_logging

    known = tstd_logging._KNOWN_SECRETS
    yield
    tstd_logging._KNOWN_SECRETS = known


@pytest.fixture(autouse=True)
def _goal_gate(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The goal gate and step questions (TD-5466) run only in tests marked ``goal_gate``.

    Every other test's scripted model writes, edits and runs commands with
    no goal, as it did before the gate.
    """
    if request.node.get_closest_marker("goal_gate") is None:
        from tstd.goal_steps import TurnGoalSteps

        monkeypatch.setattr(TurnGoalSteps, "active", lambda self: False)


@pytest.fixture(params=["gate off", pytest.param("gate on", marks=pytest.mark.goal_gate)])
def either_gate(request: pytest.FixtureRequest) -> str:
    """The test runs twice, without the goal gate and with it."""
    return str(request.param)


@pytest.fixture(autouse=True)
def _server_wait(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn waits for its model server only in tests marked ``server_wait``.

    Every other test's scripted failure ends its turn, as it did before.
    """
    if request.node.get_closest_marker("server_wait") is None:
        monkeypatch.setattr("tstd.server_wait.allowed", lambda _retry: False)


@pytest.fixture(autouse=True)
def _core_tools(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The core tool set (TD-5483) is on only in tests marked ``core_tools``.

    Every other test's requests carry every tool, as they did before the
    set, whatever ``tools.core_set`` says.
    """
    if request.node.get_closest_marker("core_tools") is None:
        from tstd.mcp.deferral import McpToolDeferral

        real = McpToolDeferral.__init__

        def _every_tool(self: McpToolDeferral, *args: Any, **kwargs: Any) -> None:
            real(self, *args, **{**kwargs, "core_set": False})

        monkeypatch.setattr(McpToolDeferral, "__init__", _every_tool)


@pytest.fixture(autouse=True)
def _cu_gate_unbound() -> Iterator[None]:
    """No daemon's computer-use gate (CU-01) outlives its test."""
    yield
    import tstd.cu_gate as cu_gate

    cu_gate.unbind()


@pytest.fixture(autouse=True)
def _no_machine_policy(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """No test reads this computer's managed policy file (TD-5419).

    A developer machine may have one; tests that want a policy point
    ``machine_policy_path`` at their own file.
    """
    from tstd import managed_policy

    missing = tmp_path_factory.getbasetemp() / "no-machine-policy" / "policy.yaml"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(managed_policy, "machine_policy_path", lambda: missing)
        yield


@pytest.fixture(autouse=True)
def _seed_test_catalog(
    request: pytest.FixtureRequest, _seeded_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """New user configs get the test catalog, since none ships (TD-5172).

    A test marked ``shipped_config`` sees the real, empty shipped catalog.
    """
    if request.node.get_closest_marker("shipped_config") is not None:
        return
    import tstd.config as config_module

    monkeypatch.setattr(config_module, "_seed_source", lambda: _seeded_config)


@pytest.fixture(autouse=True)
def _throwaway_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    # A sibling of tmp_path, not inside it: tests assert tmp_path ends up empty.
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    # TD-5223: Stop writes the computer-use stop-file. It must land in this
    # throwaway home, never in a path the machine's own env points at.
    for name in ("TST_CU_MCP_CONFIG", "TST_CU_MCP_STOP_FILE", "TST_CU_MCP_STOP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    cached_config.cache_clear()
    yield
    cached_config.cache_clear()


class _NonLearningStore(CalibrationStore):
    """A calibration store that never learns a ratio."""

    def observe(
        self, key: CalibrationKey, raw_estimate: int, prompt_tokens: int | None
    ) -> float | None:
        return None


@pytest.fixture(autouse=True)
def _no_token_calibration_from_canned_usage(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Loops in the suite do not learn token ratios by default (TD-5007).

    ``MockProvider`` reports the same canned ``prompt_tokens`` whatever
    was sent, so a ratio learned from it is not a measurement. It would
    also leak: the store is daemon-wide and most tests share one mock
    endpoint. Every test gets its own store that never learns. Tests of
    calibration inject a real ``CalibrationStore`` into ``agent_loop`` or
    patch this one back.

    A daemon started in-process turns persistence on for this per-test
    store (TD-5013). Its data dir is the test's own or, with HOME moved
    by ``_throwaway_home``, a throwaway one, and a store that never
    learns never saves. The teardown fails any test that left the
    daemon-wide store pointed into the developer's real data folder.
    """
    monkeypatch.setattr(calibration_module, "_PROCESS_STORE", _NonLearningStore())
    yield
    path = calibration_module.process_calibration_store().path
    assert path is None or not any(
        path.resolve().is_relative_to(real) for real in _REAL_USER_DATA_DIRS
    ), f"a test pointed token calibration at the real data folder: {path}"


@pytest.fixture(autouse=True)
def _fresh_vision_store(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each test starts with no host's word on image input (TD-5435).

    The store is daemon-wide and tests share mock endpoints, so an answer one
    test's listing taught would decide another's tier. A daemon started
    in-process turns persistence on for this per-test store, in the test's
    own data dir; the teardown fails a test that pointed it at the
    developer's real data folder, as for token calibration.
    """
    monkeypatch.setattr(model_vision, "_PROCESS_STORE", model_vision.VisionStore())
    yield
    path = model_vision.process_vision_store().path
    assert path is None or not any(
        path.resolve().is_relative_to(real) for real in _REAL_USER_DATA_DIRS
    ), f"a test pointed the model vision store at the real data folder: {path}"


@pytest.fixture(autouse=True)
def _empty_page_cache() -> Iterator[None]:
    """web_fetch's page cache is daemon-wide (TD-5114); tests share URLs."""
    PAGE_CACHE.clear()
    yield
    PAGE_CACHE.clear()


@pytest.fixture(autouse=True)
def _quiet_application_pings(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop the 15s ping unless the test is pinning the real cadence."""
    if request.node.name in _KEEP_REAL_PING_INTERVAL:
        return
    monkeypatch.setattr("tstd.ws.PING_INTERVAL_SECONDS", 0.0)


@pytest.fixture(autouse=True)
def _disable_embeddings_sidecar(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Do not POST the shipped embeddings sidecar from ordinary tests.

    Session open plants ``.tst/memory/*.md`` topics. A brain turn then
    POSTs ``embeddings.base_url`` (``http://127.0.0.1:8080/v1``) with a
    2s connect timeout. CI has no sidecar, so every such turn paid 2s
    and Windows tests with a 3s ``approval_request`` deadline lost the
    race (``test_remote_approve_unparks_the_agent_loop``).
    """
    if request.module.__name__.rsplit(".", 1)[-1] in _KEEP_EMBEDDINGS_FROM_CONFIG:
        return

    def _disabled(_cls: type[EmbeddingsClient], _config: ModelConfig) -> EmbeddingsClient:
        return EmbeddingsClient("", "", timeout_seconds=0.1)

    monkeypatch.setattr(EmbeddingsClient, "from_config", classmethod(_disabled))


@pytest.fixture(autouse=True)
def _redirect_windows_user_data(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``user_data_dir()`` follows ``%APPDATA%`` on Windows, not ``HOME``."""
    if sys.platform != "win32":
        return
    digest = hashlib.sha256(request.node.nodeid.encode()).hexdigest()[:16]
    profile = Path(tempfile.gettempdir()) / "tstd-pytest-profiles" / digest
    roaming = profile / "AppData" / "Roaming"
    local = profile / "AppData" / "Local"
    roaming.mkdir(parents=True, exist_ok=True)
    local.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    cached_config.cache_clear()


# Seams that would otherwise call the developer's live keychain. setup_state
# probes every named credential; a locked Secret Service waits on a prompt
# and the suite hangs (TD-1105). test_keychain* opts out because those
# modules own the backends and fake every spawn themselves.
_KEYCHAIN_SEAMS = (
    "tstd.keychain.api_key_is_stored",
    "tstd.keychain.secret_is_stored",
    "tstd.keychain.get_api_key",
    "tstd.keychain.store_api_key",
    "tstd.keychain.delete_api_key",
    "tstd.keychain.get_slack_webhook_url",
    "tstd.keychain.store_slack_webhook_url",
    "tstd.keychain.delete_slack_webhook_url",
    "tstd.keychain.get_ntfy_topic_url",
    "tstd.keychain.store_ntfy_topic_url",
    "tstd.keychain.delete_ntfy_topic_url",
    "tstd.keychain.get_discord_webhook_url",
    "tstd.keychain.store_discord_webhook_url",
    "tstd.keychain.delete_discord_webhook_url",
    "tstd.keychain.get_telegram_bot_url",
    "tstd.keychain.store_telegram_bot_url",
    "tstd.keychain.delete_telegram_bot_url",
    # TD-5015: paired computers' keys. Callers reach them through the
    # module (``keychain.get_machine_key``), so these are the only names.
    "tstd.keychain.store_machine_key",
    "tstd.keychain.get_machine_key",
    "tstd.keychain.delete_machine_key",
    "tstd.keychain.get_smtp_password",
    "tstd.keychain.store_smtp_password",
    "tstd.keychain.smtp_password_is_stored",
    "tstd.keychain.get_github_oauth",
    "tstd.keychain.store_github_oauth",
    "tstd.keychain.delete_github_oauth",
    "tstd.keychain.github_oauth_is_stored",
    # TD-5472: saved browser logins. Callers reach them through the module.
    "tstd.keychain.store_browser_login",
    "tstd.keychain.get_browser_login",
    "tstd.keychain.delete_browser_login",
    # TD-5420: the audit integrity key. Callers reach it through the module.
    "tstd.keychain.get_audit_secret",
    "tstd.keychain.store_audit_secret",
    # TD-5110: MCP server values. Callers reach them through the module.
    "tstd.keychain_mcp.store_mcp_secret",
    "tstd.keychain_mcp.get_mcp_secret",
    "tstd.keychain_mcp.delete_mcp_secret",
    "tstd.keychain_mcp.mcp_secret_is_stored",
    "tstd.daemon.api_key_is_stored",
    "tstd.notify.slack.get_slack_webhook_url",
    "tstd.notify.ntfy.get_ntfy_topic_url",
    "tstd.notify.discord.get_discord_webhook_url",
    "tstd.notify.telegram.get_telegram_bot_url",
)


async def _isolated_keychain(*_args: object, **_kwargs: object) -> Any:
    # Unavailable, as on a computer with no keychain: the audit key falls
    # back to its file (TD-5420), as it does there.
    raise KeychainUnavailable("keychain isolated in tests")


@pytest.fixture(autouse=True)
def _isolate_live_keychain(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the suite off the host Secret Service / Keychain / CredMan."""
    module_name = request.module.__name__.rsplit(".", 1)[-1]
    if module_name == "test_keychain" or module_name.startswith("test_keychain_"):
        return
    isolated: Callable[..., Awaitable[Any]] = _isolated_keychain
    for seam in _KEYCHAIN_SEAMS:
        monkeypatch.setattr(seam, isolated)


class _NoLock:
    """Lets the computer sleep whenever it wants to."""

    async def take(self, always: bool) -> None: ...

    async def let_go(self) -> None: ...


@pytest.fixture(autouse=True)
def _this_computer_may_sleep(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No daemon of a test keeps this computer awake (TD-5598).

    ``test_stay_awake`` owns the real lock and puts stand-ins into its programs' place.
    """
    if request.module.__name__.rsplit(".", 1)[-1] != "test_stay_awake":
        monkeypatch.setattr("tstd.stay_awake.system_lock", _NoLock)


@pytest.fixture(autouse=True)
def _ca_bundle_in_tmp(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The merged CA bundle (TD-5424) never lands in a real cache folder."""
    from tstd import network_trust

    cache = tmp_path_factory.getbasetemp() / "ca-bundle-cache"
    monkeypatch.setattr(network_trust, "bundle_dir", lambda: cache)


@pytest.fixture(autouse=True)
def _no_doctor_tls_probe(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Doctor's TLS row (TD-5424) makes a request to each hosted model host;
    no test reaches the network for it. test_network_trust tests the probe."""
    if request.module.__name__.endswith("test_network_trust"):
        return
    from tstd import network_trust

    async def offline(host: str, wait: float = 5.0) -> network_trust.TlsResult:
        return network_trust.TlsResult(host, True, False, f"{host}: ok (test)")

    monkeypatch.setattr(network_trust, "probe", offline)


#: What a test skips with where the user's systemd can hold no memory cap.
NO_SCOPES = "no systemd user scope with the memory controller here"


def pytest_terminal_summary(terminalreporter: Any) -> None:
    """Name the tests of the memory cap that did not run: "3 skipped" says it to nobody
    (TD-5608)."""
    skipped = terminalreporter.stats.get("skipped", [])
    names = [report.nodeid for report in skipped if NO_SCOPES in str(report.longrepr)]
    if names:
        terminalreporter.section("NOT TESTED HERE", sep="!", red=True, bold=True)
        terminalreporter.write_line(
            f"The memory cap of a command was not tried ({len(names)} skipped): {NO_SCOPES}. "
            "Its tests run in the session of a person who is signed in."
        )
        for name in names:
            terminalreporter.write_line(f"  {name}")
