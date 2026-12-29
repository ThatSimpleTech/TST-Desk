"""Which browser the engine has on each system, and whose tabs end when (TD-5591)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_security_suite import make_dispatcher
from tstd.browser import (
    ChromeBrowser,
    ChromeTab,
    MockBrowserDriver,
    PanelBrowserDriver,
    backend_available,
    browser_driver_from_config,
    checking_browser,
    close_session_tab,
    close_turn_tab,
    session_driver,
)
from tstd.browser.chrome_find import Found
from tstd.config import ModelConfig, default_config_yaml
from tstd.config_write import check_config_text
from tstd.loop import browser_offered
from tstd.tools.browser import register_browser_handlers


@pytest.fixture
def config(tmp_path: Path) -> ModelConfig:
    return check_config_text(default_config_yaml(), tmp_path / "config.yaml")


@pytest.mark.parametrize("platform", ["linux", "win32"])
async def test_chrome_is_the_browser_where_the_app_has_none(
    config: ModelConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    monkeypatch.setattr("tstd.browser.factory.sys.platform", platform)
    backend = browser_driver_from_config(config, tmp_path)
    assert isinstance(backend, ChromeBrowser)
    assert isinstance(session_driver(backend, "chat-1"), ChromeTab)
    assert checking_browser(config, tmp_path, backend) is backend
    dispatcher = make_dispatcher(tmp_path)
    register_browser_handlers(dispatcher, backend)
    # None is found on this computer: not offered, and a call says why.
    assert await browser_offered(dispatcher) is False
    chat = SimpleNamespace(id="chat-1")
    result = await dispatcher.dispatch(
        "tc", "browser_navigate", {"url": "https://example.com/"}, session=chat
    )
    assert (result.status, result.error_code) == ("error", "no_browser")
    assert "none in tests" in result.output
    found = Found("Google Chrome", "/opt/chrome")
    monkeypatch.setattr("tstd.browser.chrome.find_browser", lambda _program="": found)
    backend = browser_driver_from_config(config, tmp_path)
    assert await backend_available(backend) is True


async def test_on_macos_a_chrome_looks_at_pages_beside_the_panel(
    config: ModelConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tstd.browser.factory.sys.platform", "darwin")
    backend = browser_driver_from_config(config, tmp_path)
    assert isinstance(backend, PanelBrowserDriver)
    beside = checking_browser(config, tmp_path, backend)
    assert isinstance(beside, ChromeBrowser)
    assert checking_browser(config, tmp_path, MockBrowserDriver()) is None


async def test_only_chromes_page_ends_with_the_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[object] = []

    async def close(tab: object) -> None:
        closed.append(tab)

    monkeypatch.setattr("tstd.browser.chrome.ChromeTab.close", close)
    monkeypatch.setattr("tstd.browser.panel.PanelTab.close", close)
    chrome, panel = ChromeBrowser(tmp_path), PanelBrowserDriver(tmp_path / "browser.sock")
    for backend in (chrome, panel, MockBrowserDriver()):
        await close_turn_tab(backend, "chat-1")
    assert closed == [chrome.tab("chat-1")]
    closed.clear()
    for backend in (chrome, panel, MockBrowserDriver()):
        await close_session_tab(backend, "chat-1")
    assert len(closed) == 2
