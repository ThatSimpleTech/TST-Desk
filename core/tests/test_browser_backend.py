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
    PanelAndChrome,
    PanelBrowserDriver,
    PanelTab,
    agents_chrome,
    backend_available,
    browser_driver_from_config,
    close_session_tab,
    close_turn_tab,
    session_driver,
    side_panel,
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
    assert agents_chrome(backend) is backend and side_panel(backend) is None
    dispatcher = make_dispatcher(tmp_path)
    register_browser_handlers(dispatcher, backend)
    # None is found on this computer: not offered, and a call says why.
    assert await browser_offered(dispatcher) == set()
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
    register_browser_handlers(dispatcher, backend)
    offered = await browser_offered(dispatcher)
    assert offered is not None and {"browser_check", "browser_navigate"} <= offered
    # It is signed in nowhere, and types no saved password.
    assert "browser_sign_in" not in offered


async def test_the_program_named_in_the_settings_file_is_the_one(
    config: ModelConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    named: list[str] = []

    def find(program: str = "") -> Found:
        named.append(program)
        return Found("Chromium", program)

    monkeypatch.setattr("tstd.browser.factory.sys.platform", "linux")
    monkeypatch.setattr("tstd.browser.chrome.find_browser", find)
    odd = config.computer_use.model_copy(update={"browser_program": "/srv/odd/chromium"})
    config = config.model_copy(update={"computer_use": odd})
    assert await backend_available(browser_driver_from_config(config, tmp_path)) is True
    assert named == ["/srv/odd/chromium"]


async def test_on_macos_chrome_is_beside_the_panel(
    config: ModelConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tstd.browser.factory.sys.platform", "darwin")
    backend = browser_driver_from_config(config, tmp_path)
    assert isinstance(backend, PanelAndChrome)
    assert isinstance(agents_chrome(backend), ChromeBrowser)
    assert side_panel(backend) is backend.panel
    assert agents_chrome(MockBrowserDriver()) is None and side_panel(MockBrowserDriver()) is None
    dispatcher = make_dispatcher(tmp_path)
    register_browser_handlers(dispatcher, backend)
    assert await browser_offered(dispatcher) == set()
    # While no window runs there is no panel, but a page can still be looked at.
    found = Found("Google Chrome", "/Applications/chrome")
    monkeypatch.setattr("tstd.browser.chrome.find_browser", lambda _program="": found)
    register_browser_handlers(dispatcher, browser_driver_from_config(config, tmp_path))
    assert await browser_offered(dispatcher) == {"browser_check"}


async def test_only_chromes_page_ends_with_the_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[object] = []

    async def close(tab: object) -> None:
        closed.append(tab)

    monkeypatch.setattr("tstd.browser.chrome.ChromeTab.close", close)
    monkeypatch.setattr("tstd.browser.panel.PanelTab.close", close)
    chrome, panel = ChromeBrowser(tmp_path), PanelBrowserDriver(tmp_path / "browser.sock")
    both = PanelAndChrome(panel, chrome)
    both.goes_to("chat-1", chrome=True)
    for backend in (chrome, panel, both, MockBrowserDriver()):
        await close_turn_tab(backend, "chat-1")
    assert closed == [chrome.tab("chat-1")] * 2
    # The next turn's tools begin with the page that the person has in front of them.
    assert isinstance(both.tab("chat-1"), PanelTab)
    closed.clear()
    for backend in (chrome, panel, both, MockBrowserDriver()):
        chrome.tab("chat-1")
        await close_session_tab(backend, "chat-1")
    assert [type(tab) for tab in closed] == [ChromeTab, PanelTab, ChromeTab, PanelTab]
    # A deleted chat never comes again: once its page is closed, nothing of it is kept.
    chrome.tab("chat-1")
    await close_session_tab(both, "chat-1")
    assert chrome._tabs == {}
