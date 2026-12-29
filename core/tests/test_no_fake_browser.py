"""Browser tools say when no real browser is behind them (CU-09, TD-5471).

Until TD-5471 the shipped default was `computer_use.browser: mock`, and
Playwright is not a dependency, so in a packaged app the browser tools ran
against the mock: browser_navigate("https://example.com/") reported success
and a 1x1 PNG came back, with no hint that nothing was opened. Now the
default is TST Desk's own browser, and the stand-in is never offered.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_security_suite import make_dispatcher
from tstd.browser import side_panel
from tstd.browser.factory import browser_driver_from_config
from tstd.browser.mock import MockBrowserDriver
from tstd.config import ComputerUseConfig, default_config_yaml
from tstd.config_write import check_config_text
from tstd.loop import browser_offered
from tstd.tools.browser import register_browser_handlers


async def test_the_stand_in_refuses_says_why_and_is_not_offered(tmp_path: Path) -> None:
    shipped = check_config_text(default_config_yaml(), tmp_path / "config.yaml")
    # Only code can ask for mock now: a file's mock loads as panel (below).
    config = shipped.model_copy(update={"computer_use": ComputerUseConfig(browser="mock")})
    driver = browser_driver_from_config(config, tmp_path)
    assert isinstance(driver, MockBrowserDriver) and driver.stands_in
    dispatcher = make_dispatcher(tmp_path)
    register_browser_handlers(dispatcher, driver)
    assert await browser_offered(dispatcher) == set()
    for name, args in (
        ("browser_navigate", {"url": "https://example.com/"}),
        ("browser_screenshot", {}),
        ("browser_read", {}),
    ):
        result = await dispatcher.dispatch("tc", name, args)
        assert result.status == "error" and result.error_code == "no_real_browser"
        assert "nothing was opened" in result.output


async def test_the_shipped_default_is_the_apps_own_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only the macOS app has one; elsewhere it is Chrome (test_browser_backend, TD-5591).
    monkeypatch.setattr("tstd.browser.factory.sys.platform", "darwin")
    config = check_config_text(default_config_yaml(), tmp_path / "config.yaml")
    driver = browser_driver_from_config(config, tmp_path)
    assert side_panel(driver) is not None
    dispatcher = make_dispatcher(tmp_path)
    register_browser_handlers(dispatcher, driver)
    # No TST Desk app serves the socket here: not offered, and a call says why.
    assert await browser_offered(dispatcher) == set()
    chat = SimpleNamespace(id="chat-1")
    result = await dispatcher.dispatch(
        "tc", "browser_navigate", {"url": "https://example.com/"}, session=chat
    )
    assert result.status == "error" and result.error_code == "no_browser"
    assert "the TST Desk app isn't running" in result.output


def test_an_old_copys_mock_loads_as_the_apps_own_browser(tmp_path: Path) -> None:
    # Every config.yaml copied before TD-5471 says mock, the old default.
    old = default_config_yaml().replace("browser: panel", "browser: mock")
    assert "browser: mock" in old
    config = check_config_text(old, tmp_path / "config.yaml")
    assert config.computer_use.browser == "panel"


async def test_a_mock_a_test_builds_still_scripts_pages(tmp_path: Path) -> None:
    dispatcher = make_dispatcher(tmp_path)
    register_browser_handlers(
        dispatcher, MockBrowserDriver(pages={"https://example.com/": "Example"})
    )
    offered = await browser_offered(dispatcher)
    assert offered is not None and "browser_navigate" in offered
    # Nothing here can look at a page the way browser_check does.
    assert "browser_check" not in offered
    result = await dispatcher.dispatch("tc", "browser_navigate", {"url": "https://example.com/"})
    assert result.status == "success"
