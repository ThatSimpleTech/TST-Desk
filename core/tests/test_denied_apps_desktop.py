"""The denied apps list holds for the pointer, keyboard and screenshot tools (CU-02)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_desktop_tools import _dispatcher
from tstd.cu_policy import CuPolicy, save_cu_policy
from tstd.desktop.mock import MockDesktopDriver


@pytest.fixture
def denied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "cu.yaml"
    monkeypatch.setenv("TST_CU_MCP_CONFIG", str(path))
    save_cu_policy(CuPolicy(denied_apps=("Slack", "1Password")), path)
    return path


CALLS = [
    ("desktop_screenshot", {}),
    ("desktop_move", {"x": 1, "y": 1}),
    ("desktop_click", {"x": 1, "y": 1}),
    ("desktop_type", {"text": "hi"}),
    ("desktop_scroll", {"dy": 3}),
]


@pytest.mark.parametrize(("name", "args"), CALLS)
async def test_nothing_happens_while_a_denied_app_is_in_front(
    tmp_path: Path, denied: Path, name: str, args: dict[str, object]
) -> None:
    driver = MockDesktopDriver()
    driver.foreground_app, driver.foreground_title = "Slack", "general"
    dispatcher, _ = _dispatcher(tmp_path, driver)
    result = await dispatcher.dispatch("tc", name, args)
    assert result.status == "error" and result.error_code == "denied_app"
    assert driver.actuations == [] and driver.calls == []


async def test_a_title_match_counts_too(tmp_path: Path, denied: Path) -> None:
    driver = MockDesktopDriver()
    driver.foreground_app, driver.foreground_title = "Firefox", "1Password — vault"
    dispatcher, _ = _dispatcher(tmp_path, driver)
    result = await dispatcher.dispatch("tc", "desktop_click", {"x": 1, "y": 1})
    assert result.error_code == "denied_app"


async def test_another_app_in_front_runs(tmp_path: Path, denied: Path) -> None:
    driver = MockDesktopDriver()
    driver.foreground_app, driver.foreground_title = "Terminal", "zsh"
    dispatcher, _ = _dispatcher(tmp_path, driver)
    result = await dispatcher.dispatch("tc", "desktop_click", {"x": 1, "y": 1})
    assert result.status == "success"


async def test_an_unreadable_front_window_fails_closed(
    tmp_path: Path, denied: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = MockDesktopDriver()

    async def broken() -> dict[str, object]:
        raise RuntimeError("no display")

    monkeypatch.setattr(driver, "foreground_window", broken)
    dispatcher, _ = _dispatcher(tmp_path, driver)
    result = await dispatcher.dispatch("tc", "desktop_type", {"text": "hi"})
    assert result.error_code == "denied_app_unknown"
    assert driver.actuations == []


async def test_an_app_that_comes_to_front_during_grounding_is_caught(
    tmp_path: Path, denied: Path
) -> None:
    # The audit of CU-02: the front window was checked before the grounding
    # call, which takes seconds; a denied app could take focus in between.
    from tstd.desktop.grounding_client import GroundingResult
    from tstd.tools.desktop import desktop_click
    from tstd.tools.results import HandlerRefusal

    driver = MockDesktopDriver()
    driver.foreground_app, driver.foreground_title = "Terminal", "zsh"

    class FocusStealer:
        enabled = True

        async def locate(self, png: bytes, target: str, **_: object) -> GroundingResult:
            driver.foreground_app, driver.foreground_title = "Slack", "general"
            return GroundingResult(
                x=5.0, y=5.0, latency_ms=1.0, cost=0.0, source="model", reason="hit"
            )

    with pytest.raises(HandlerRefusal) as refused:
        await desktop_click(object(), 1, 1, driver, target="Send", grounding_client=FocusStealer())
    assert refused.value.code == "denied_app"
    assert driver.actuations == []


async def test_browser_tools_close_with_the_switch_too(tmp_path: Path) -> None:
    # Headless browser_* tools are decoupled from the OS desktop CU kill switch;
    # desktop_* tools remain gated when CU is switched off.
    from tests.test_cu_gate import _defs
    from tests.test_security_suite import make_dispatcher
    from tstd import cu_gate
    from tstd.loop import _cu_offered

    cu_gate.bind(lambda: "computer use is switched off in Settings")
    try:
        offered = _cu_offered(
            _defs("desktop_click", "browser_navigate", "browser_click", "web_fetch")
        )
        assert offered is not None
        assert [d.function.name for d in offered if d.function] == [
            "browser_navigate",
            "browser_click",
            "web_fetch",
        ]
        dispatcher = make_dispatcher(tmp_path)
        result = await dispatcher.dispatch("tc", "desktop_click", {"x": 1, "y": 1})
        assert result.error_code == "computer_use_closed"
    finally:
        cu_gate.unbind()


def test_an_mcp_server_named_like_a_builtin_is_not_gated() -> None:
    from tstd import cu_gate

    assert not cu_gate.is_gated_tool("browser_click") and cu_gate.is_gated_tool("desktop_type")
    assert not cu_gate.is_gated_tool("browser_use__navigate")
    assert not cu_gate.is_gated_tool("desktop_notes__add")
