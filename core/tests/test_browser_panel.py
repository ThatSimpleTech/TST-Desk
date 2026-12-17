"""TST Desk's own browser over the host socket (TD-5471).

Every op against a scripted host on a real Unix socket: the request the
driver writes, how the reply maps back, a refusal, a missing socket, a
host that quits mid-request, and one that never answers.
"""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest

from tests.browser_host import DROP, GARBAGE, HANG, fake_host, ok, refuse, short_socket_path
from tstd.browser import TINY_PNG, BrowserError
from tstd.browser.backend import backend_available, close_session_tab, session_driver
from tstd.browser.page_read import ELEMENTS_CAP, TEXT_CAP
from tstd.browser.panel import NO_BROWSER, NO_TAB, PanelBrowserDriver, PanelTab

TAB = "0b9d6c3e-5f0e-4d1e-9d55-1f3f3b0a7c21"


def _script(request: dict[str, Any]) -> str:
    script = request.get("script")
    assert isinstance(script, str)
    return script


async def test_status_makes_it_available_and_the_answer_is_kept(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: ok(platform="macos", tabs=[])) as host:
        driver = PanelBrowserDriver(host.path)
        assert await driver.available() is True
        assert await driver.available() is True
        # The second answer came from the cache: one status on the wire.
        assert host.requests == [{"op": "status"}]


async def test_a_missing_socket_is_unavailable_and_every_op_says_why(tmp_path: Path) -> None:
    path, _ = short_socket_path(tmp_path)
    driver = PanelBrowserDriver(path)
    assert await driver.available() is False
    with pytest.raises(BrowserError) as err:
        await driver.tab(TAB).navigate("https://example.com/")
    assert err.value.code == "no_browser"
    assert err.value.message == NO_BROWSER


async def test_open_sends_the_tab_url_and_load_wait(tmp_path: Path) -> None:
    reply = ok(url="https://example.com/", title="Example Domain", loading=False)
    async with fake_host(tmp_path, lambda r: reply) as host:
        page = await PanelBrowserDriver(host.path).tab(TAB).navigate("https://example.com")
    assert host.requests == [
        {"op": "open", "tab": TAB, "url": "https://example.com", "timeout_ms": 30_000}
    ]
    assert page == {"url": "https://example.com/", "title": "Example Domain", "loading": False}


async def test_go_sends_the_action(tmp_path: Path) -> None:
    reply = ok(url="https://a.test/", title="A", loading=True)
    async with fake_host(tmp_path, lambda r: reply) as host:
        page = await PanelBrowserDriver(host.path).tab(TAB).go("back")
    assert host.requests == [{"op": "go", "tab": TAB, "action": "back", "timeout_ms": 30_000}]
    assert page["loading"] is True


async def test_click_maps_the_focused_element(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: ok(focused="input")) as host:
        result = await PanelBrowserDriver(host.path).tab(TAB).click(12.5, 40, "right")
    assert host.requests == [
        {"op": "click", "tab": TAB, "x": 12.5, "y": 40, "button": "right", "count": 1}
    ]
    assert result == {"clicked": {"x": 12.5, "y": 40}, "button": "right", "focused": "input"}


async def test_keys_types_then_presses(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: ok(typed=5)) as host:
        tab = PanelBrowserDriver(host.path).tab(TAB)
        result = await tab.keys(text="hello", key="Enter", modifiers=["shift"])
        typed = await tab.type_text("hi")
    assert host.requests == [
        {"op": "keys", "tab": TAB, "text": "hello", "key": "Enter", "modifiers": ["shift"]},
        {"op": "keys", "tab": TAB, "text": "hi"},
    ]
    assert result == {"typed_chars": 5, "pressed": "shift+Enter"}
    assert typed == {"typed_chars": 5}


async def test_snapshot_decodes_the_png(tmp_path: Path) -> None:
    png = base64.b64encode(TINY_PNG).decode()
    async with fake_host(tmp_path, lambda r: ok(png=png, width=1, height=1)) as host:
        raw = await PanelBrowserDriver(host.path).tab(TAB).screenshot_png()
    assert host.requests == [{"op": "snapshot", "tab": TAB}]
    assert raw == TINY_PNG


async def test_close_names_the_tab(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: ok()) as host:
        await PanelBrowserDriver(host.path).tab(TAB).close()
    assert host.requests == [{"op": "close", "tab": TAB}]


async def test_scroll_is_page_script_and_reports_the_real_move(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: ok(value={"dx": 0, "dy": 120})) as host:
        result = await PanelBrowserDriver(host.path).tab(TAB).scroll(dy=400)
    (request,) = host.requests
    assert request["op"] == "eval" and request["tab"] == TAB
    # The arguments ride as a JSON literal at the end of the call.
    assert _script(request).endswith(")([0, 400])")
    assert result["scrolled"] == {"dx": 0, "dy": 120}
    assert "less than asked" in result["note"]


async def test_wait_polls_for_the_selector(tmp_path: Path) -> None:
    answers = iter([False, False, True])
    async with fake_host(tmp_path, lambda r: ok(value=next(answers))) as host:
        result = await PanelBrowserDriver(host.path).tab(TAB).wait(5_000, "#done")
    assert host.ops() == ["eval", "eval", "eval"]
    assert _script(host.requests[0]).endswith('("#done")')
    assert result["found"] is True and result["selector"] == "#done"


async def test_wait_gives_up_after_its_timeout(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: ok(value=False)) as host:
        with pytest.raises(BrowserError) as err:
            await PanelBrowserDriver(host.path).tab(TAB).wait(200, "#never")
    assert err.value.code == "timeout"
    assert "#never" in err.value.message


async def test_hit_test_and_candidates_reuse_the_page_scripts(tmp_path: Path) -> None:
    node = {"tag": "button", "role": "", "name": "Go", "box": {"x": 1, "y": 2, "width": 3}}

    def answer(request: dict[str, Any]) -> object:
        if "elementFromPoint(x, y)" in _script(request):
            return ok(value={"xpath": "/html[1]", "role": "link", "box": {"x": 5, "y": 6}})
        return ok(value=[node, "junk"])

    async with fake_host(tmp_path, answer) as host:
        tab = PanelBrowserDriver(host.path).tab(TAB)
        hit = await tab.hit_test(5, 6)
        candidates = await tab.extract_candidates()
    assert hit["xpath"] == "/html[1]" and hit["role"] == "link"
    assert candidates == [node]


async def test_read_page_caps_text_and_elements(tmp_path: Path) -> None:
    element = {"tag": "a", "role": "", "name": "x" * 500, "box": {"x": 0, "y": 0, "width": 10}}
    value = {
        "url": "https://big.test/",
        "title": "Big",
        "text": "t" * (TEXT_CAP + 50),
        "text_chars": 90_000,
        "elements": [element] * (ELEMENTS_CAP + 1),
        "view": {"width": 1280, "height": 800, "scroll_y": 0, "page_height": 5000},
    }
    async with fake_host(tmp_path, lambda r: ok(value=value)) as host:
        page = await PanelBrowserDriver(host.path).tab(TAB).read_page()
    assert json.loads(_script(host.requests[0]).rsplit("(", 1)[1].rstrip(")")) == {
        "text": TEXT_CAP,
        "elements": ELEMENTS_CAP,
    }
    assert len(page.text) == TEXT_CAP and page.text_cut and page.text_chars == 90_000
    assert len(page.elements) == ELEMENTS_CAP and page.elements_cut
    assert len(page.elements[0].name) == 120
    assert (page.elements[0].x, page.elements[0].w) == (5, 10)


async def test_a_page_that_answers_nonsense_is_a_script_error(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: ok(value="not a page")) as host:
        with pytest.raises(BrowserError) as err:
            await PanelBrowserDriver(host.path).tab(TAB).read_page()
    assert err.value.code == "script_error"


async def test_a_refusal_keeps_the_hosts_code_and_words(tmp_path: Path) -> None:
    message = "That is not an address."
    async with fake_host(tmp_path, lambda r: refuse("bad_request", message)) as host:
        with pytest.raises(BrowserError) as err:
            await PanelBrowserDriver(host.path).tab(TAB).navigate("not an address")
    assert (err.value.code, err.value.message) == ("bad_request", message)


async def test_any_address_goes_to_the_host_as_given(tmp_path: Path) -> None:
    # The owner's call: no scheme or host is refused on the daemon's side.
    addresses = ["file:///etc/hosts", "data:text/html,<p>hi</p>", "about:blank", "http://x.test"]
    async with fake_host(tmp_path, lambda r: ok(url=r["url"], title="", loading=False)) as host:
        tab = PanelBrowserDriver(host.path).tab(TAB)
        for address in addresses:
            await tab.navigate(address)
    assert [r["url"] for r in host.requests] == addresses


async def test_open_names_downloads_once_there_are_some(tmp_path: Path) -> None:
    saved = ["/Users/me/Downloads/report.pdf"]
    reply = ok(url="https://a.test/r", title="R", loading=False, downloads=saved)
    async with fake_host(tmp_path, lambda r: reply) as host:
        page = await PanelBrowserDriver(host.path).tab(TAB).navigate("https://a.test/r")
    assert page["downloads"] == saved


async def test_read_page_lists_only_this_tabs_downloads(tmp_path: Path) -> None:
    value = {"url": "https://a.test/", "title": "A", "text": "hi", "text_chars": 2}
    tabs = [
        {"tab": "other", "url": "", "title": "", "loading": False, "downloads": ["/d/x.zip"]},
        {"tab": TAB, "url": "", "title": "", "loading": False, "downloads": ["/d/a", "/d/b"]},
    ]

    def answer(request: dict[str, Any]) -> object:
        return ok(tabs=tabs) if request["op"] == "status" else ok(value=value)

    async with fake_host(tmp_path, answer) as host:
        page = await PanelBrowserDriver(host.path).tab(TAB).read_page()
    assert host.ops() == ["eval", "status"]
    assert page.downloads == ["/d/a", "/d/b"]


async def test_no_tab_tells_the_model_what_to_do(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: refuse("no_tab", "no such tab")) as host:
        with pytest.raises(BrowserError) as err:
            await PanelBrowserDriver(host.path).tab(TAB).click(1, 1)
    assert (err.value.code, err.value.message) == ("no_tab", NO_TAB)


async def test_an_unknown_code_is_failed(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: refuse("exploded", "boom")) as host:
        with pytest.raises(BrowserError) as err:
            await PanelBrowserDriver(host.path).tab(TAB).screenshot_png()
    assert (err.value.code, err.value.message) == ("failed", "boom")


@pytest.mark.parametrize("answer", [GARBAGE, b"[1, 2]\n", {"ok": True}])
async def test_a_reply_that_cannot_be_read_is_failed(tmp_path: Path, answer: object) -> None:
    async with fake_host(tmp_path, lambda r: answer) as host:
        with pytest.raises(BrowserError) as err:
            await PanelBrowserDriver(host.path).tab(TAB).screenshot_png()
    assert err.value.code == "failed"


async def test_a_host_that_closes_mid_request_is_no_browser(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: DROP) as host:
        driver = PanelBrowserDriver(host.path)
        with pytest.raises(BrowserError) as err:
            await driver.tab(TAB).click(1, 1)
        assert err.value.code == "no_browser"
        # The failure is remembered: the next offer check does not ask again.
        assert await driver.available() is False
        assert host.ops() == ["click"]


async def test_a_host_that_never_answers_times_out(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: HANG) as host:
        driver = PanelBrowserDriver(host.path, op_timeout_s=0.2)
        started = asyncio.get_running_loop().time()
        with pytest.raises(BrowserError) as err:
            await driver.tab(TAB).click(1, 1)
        assert err.value.code == "timeout"
        assert asyncio.get_running_loop().time() - started < 5
        # A hung host is not offered either.
        assert await PanelBrowserDriver(host.path).available() is False


@pytest.mark.parametrize("bad", ["", "a b", "x" * 65, "../etc"])
def test_a_tab_id_the_host_would_refuse_is_refused_here(bad: str) -> None:
    with pytest.raises(BrowserError) as err:
        PanelBrowserDriver(Path("/nowhere")).tab(bad)
    assert err.value.code == "bad_request"


async def test_each_chat_gets_its_own_tab_and_a_deleted_chat_closes_it(tmp_path: Path) -> None:
    async with fake_host(tmp_path, lambda r: ok()) as host:
        backend = PanelBrowserDriver(host.path)
        tab = session_driver(backend, "chat-1")
        assert isinstance(tab, PanelTab) and tab.tab_id == "chat-1"
        assert await backend_available(backend) is True
        await close_session_tab(backend, "chat-2")
    assert host.requests[-1] == {"op": "close", "tab": "chat-2"}
    # No app: closing is best effort and does not raise.
    await close_session_tab(backend, "chat-3")
