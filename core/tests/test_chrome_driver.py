"""The agent's Chrome against a stand-in that speaks its protocol (TD-5591).

How it starts and what it remembers, what goes over the pipe for each step,
and what a call says when the browser dies, stops answering or is stopped.
What a page really does is in ``test_chrome_real.py``.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import signal
import sys
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import tstd.browser.chrome as chrome
import tstd.browser.chrome_check as chrome_check
from tstd.browser import BrowserError, ChromeBrowser, ChromeTab, PageCheck, size_from, step_from
from tstd.browser.chrome_find import Found
from tstd.job_checks import JobChecks
from tstd.session import Session
from tstd.step_checks import StepChecks
from tstd.tools import browser as tools
from tstd.tools.browser import browser_navigate
from tstd.tools.results import HandlerRefusal, ToolResult

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the stand-in takes its pipes at the descriptors 3 and 4"
)

CARD, SLOW = "ANGLE (Maker, Card 9)", "ANGLE (Google, Vulkan (SwiftShader driver))"
WEB = "http://a.test/"


class Bench:
    """A stand-in to start, and what it was told."""

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.data = folder / "data"
        self.log = folder / "log.jsonl"
        self.plan: dict[str, Any] = {"log": str(self.log), "draws": {"software": SLOW}}
        self.ways: tuple[str, ...] = ("software",)
        self.browsers: list[ChromeBrowser] = []
        self._monkeypatch = monkeypatch
        program = folder / "chrome"
        stand_in = Path(__file__).with_name("chrome_stand_in.py")
        program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{stand_in}" "$@"\n')
        program.chmod(0o755)
        self.found = Found("Google Chrome", str(program))
        monkeypatch.setattr(chrome, "find_browser", lambda _program="": self.found)
        monkeypatch.setattr(chrome, "ways_to_draw", lambda: self.ways)
        paths = [str(Path(__file__).parents[1]), os.environ.get("PYTHONPATH", "")]
        monkeypatch.setenv("PYTHONPATH", os.pathsep.join(p for p in paths if p))

    def browser(self, **plan: Any) -> ChromeBrowser:
        """A browser whose stand-in follows *plan*, from its next start on."""
        self.plan |= plan
        self._monkeypatch.setenv("STAND_IN", json.dumps(self.plan))
        self.browsers.append(ChromeBrowser(self.data))
        return self.browsers[-1]

    def told(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def asked(self, method: str) -> list[dict[str, Any]]:
        return [line["params"] for line in self.told() if line.get("method") == method]

    def opened(self) -> list[str]:
        """The pages it was sent to, without the empty one between two of them."""
        return [p["url"] for p in self.asked("Page.navigate") if p["url"] != "about:blank"]

    def starts(self) -> list[str]:
        return [line["started"] for line in self.told() if "started" in line]


@pytest.fixture
async def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Bench]:
    bench = Bench(tmp_path, monkeypatch)
    yield bench
    for browser in bench.browsers:
        await browser.aclose()
    left = bench.data / "browser-run"
    assert not left.exists() or list(left.iterdir()) == []


@pytest.fixture
def tab(bench: Bench) -> ChromeTab:
    return bench.browser().tab("chat-1")


async def look(tab: ChromeTab, *raw: dict[str, Any], **more: Any) -> PageCheck:
    return await tab.check(WEB, steps=[step_from(one) for one in raw], **more)


def how(result: PageCheck) -> list[tuple[bool, str]]:
    return [(step.ok, step.message) for step in result.sizes[0].steps]


def unguessed(address: str) -> str:
    """*address* without the part that no page can guess."""
    plain, times = re.subn(r"-[0-9a-f]{16}(?=\.tst-desk\.localhost/)", "", address)
    assert times == 1, address
    return plain


def real(path: Path) -> str:
    return os.path.realpath(path)


async def until(true: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
        while not true():  # noqa: ASYNC110 - nothing tells when it is so
            await asyncio.sleep(0.01)


# -- starting ----------------------------------------------------------------


async def test_nothing_starts_before_a_page_is_opened(bench: Bench) -> None:
    browser = bench.browser()
    assert await browser.available()
    with pytest.raises(BrowserError) as refused:
        await browser.tab("chat-1").check(None)
    assert refused.value.code == "no_tab"
    assert not bench.log.exists()


@pytest.mark.parametrize(
    ("draws", "tried"),
    [
        ({"plain": CARD}, ["plain"]),
        ({"plain": SLOW, "vulkan": CARD}, ["plain", "vulkan"]),
        ({"plain": "", "vulkan": SLOW, "software": SLOW}, ["plain", "vulkan", "software"]),
    ],
)
async def test_what_draws_is_tried_once_and_kept(
    bench: Bench, draws: dict[str, str], tried: list[str]
) -> None:
    bench.ways = ("plain", "vulkan", "software")
    result = await look(bench.browser(draws=draws).tab("chat-1"))
    assert result.by_card is (tried[-1] != "software")
    assert bench.starts() == tried
    kept = json.loads((bench.data / "browser.json").read_text())
    assert (bench.data / "browser.json").stat().st_mode & 0o777 == 0o600
    assert kept == {
        "program": bench.found.program,
        "version": "1.2.3.4",
        "drawing": tried[-1],
    }
    await look(bench.browser().tab("chat-1"))  # the next start of the engine
    assert bench.starts() == [*tried, tried[-1]]


async def test_a_new_version_or_a_lost_card_is_tried_again(bench: Bench) -> None:
    bench.ways = ("plain", "vulkan", "software")
    await look(bench.browser(draws={"plain": CARD}).tab("chat-1"))
    await look(bench.browser(version="2.0.0.0").tab("chat-1"))
    assert bench.starts() == ["plain", "plain", "plain"]
    assert json.loads((bench.data / "browser.json").read_text())["version"] == "2.0.0.0"
    result = await look(bench.browser(draws={"software": SLOW}).tab("chat-1"))
    assert result.by_card is False
    assert bench.starts()[3:] == ["plain", "plain", "vulkan", "software"]


async def test_a_browser_that_never_can_start_is_not_offered_again(bench: Bench) -> None:
    browser = bench.browser(says="FATAL: No usable sandbox! Update your kernel or see ...")
    assert await browser.available()
    with pytest.raises(BrowserError) as refused:
        await look(browser.tab("chat-1"))
    assert refused.value.code == "no_browser"
    assert "isn't started without" in refused.value.message
    assert not await browser.available()
    assert (await browser.describe()).why == refused.value.message


async def test_a_bad_start_is_told_and_the_next_call_tries_again(
    bench: Bench, tmp_path: Path
) -> None:
    tab = bench.browser(fails_once=str(tmp_path / "failed")).tab("chat-1")
    with pytest.raises(BrowserError, match="Google Chrome did not start: a bad day"):
        await look(tab)
    assert (await look(tab)).ok


async def test_no_browser_says_why(bench: Bench) -> None:
    bench.found = Found(why="No Chrome was found.")
    browser = bench.browser()
    assert not await browser.available()
    assert (await browser.describe()).why == "No Chrome was found."
    with pytest.raises(BrowserError, match="No Chrome was found"):
        await look(browser.tab("chat-1"))


async def test_stop_while_it_starts_leaves_nothing(bench: Bench) -> None:
    browser = bench.browser()
    looking = asyncio.create_task(look(browser.tab("chat-1")))
    await until(lambda: (bench.data / "browser-run").exists())
    looking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await looking
    await browser.aclose()
    assert list((bench.data / "browser-run").iterdir()) == []
    for line in bench.told() if bench.log.exists() else []:
        if "pid" in line:
            with pytest.raises(ProcessLookupError):
                os.kill(line["pid"], 0)


async def test_what_is_called_off_before_it_began_leaves_no_loose_end(bench: Bench) -> None:
    """An answer for a page that had just gone was warned about as never awaited (TD-5591)."""

    async def answer() -> None:
        raise AssertionError("it had been called off")

    work = answer()
    task = bench.browser().keep(work)
    task.cancel()
    await asyncio.wait({task})
    await asyncio.sleep(0)
    assert inspect.getcoroutinestate(work) == inspect.CORO_CLOSED


# -- one look ----------------------------------------------------------------


async def test_the_empty_tab_lies_in_front_after_every_call(bench: Bench, tab: ChromeTab) -> None:
    def in_front() -> str:
        return str(bench.asked("Target.activateTarget")[-1]["targetId"])

    await look(tab)
    assert tab._page is not None
    empty, page = tab._page.empty_tab, tab._page.target
    await until(lambda: in_front() == empty)
    assert page in {str(params["targetId"]) for params in bench.asked("Target.activateTarget")}
    for call in (
        look(tab, {"run": "never()"}, timeout_s=0.2),
        tab.check("http://nobody.test/"),
        tab.click(1, 2),
        tab.screenshot_png(),
        tab.keys(key="Enter"),
    ):
        count = len(bench.asked("Target.activateTarget"))
        await call
        await until(
            lambda before=count: (
                in_front() == empty and len(bench.asked("Target.activateTarget")) >= before + 2
            )
        )


async def test_the_last_page_is_left_before_the_tab_is_in_front_again(
    bench: Bench, tab: ChromeTab
) -> None:
    """In front once more, a heavy one would hold up the page that is asked for."""
    await look(tab)
    assert tab._page is not None
    empty = tab._page.empty_tab
    for again in (lambda: look(tab), lambda: tab.navigate("http://b.test/")):
        before = len(bench.told())
        await again()
        steps: list[str] = []
        for line in bench.told()[before:]:
            if line.get("method") == "Target.activateTarget":
                steps.append("empty" if line["params"]["targetId"] == empty else "page")
            elif line.get("method") == "Page.navigate":
                steps.append(line["params"]["url"])
        while steps[0] == "empty":
            del steps[0]
        assert steps[:2] == ["about:blank", "page"] and steps[2].startswith("http://")


async def test_both_tabs_are_in_the_chats_own_jar(bench: Bench) -> None:
    browser = bench.browser()
    await look(browser.tab("chat-1"))
    await look(browser.tab("chat-2"))
    assert len(bench.starts()) == 1
    jars = [params["browserContextId"] for params in bench.asked("Target.createTarget")]
    assert jars[0] == jars[1] != jars[2] == jars[3]


async def test_the_page_is_opened_anew_at_each_size(bench: Bench, tab: ChromeTab) -> None:
    result = await look(
        tab, {"run": "a()"}, {"picture": True}, sizes=[size_from("390x844"), size_from("1280x720")]
    )
    assert result.ok
    assert [str(seen.size) for seen in result.sizes] == ["390x844", "1280x720"]
    assert [seen.too_wide for seen in result.sizes] == [True, False]  # 500 wide in both
    assert len(bench.opened()) == 2
    windows = bench.asked("Emulation.setDeviceMetricsOverride")[-2:]
    assert [(w["width"], w["mobile"]) for w in windows] == [(390, True), (1280, False)]
    # Going on with the open page: the size stays, and nothing is loaded.
    again = await tab.check(None)
    assert [str(seen.size) for seen in again.sizes] == ["1280x720"]
    assert len(again.sizes[0].pictures) == 1
    assert len(bench.opened()) == 2


async def test_an_expect_that_isnt_true_doesnt_end_the_steps(bench: Bench) -> None:
    tab = bench.browser(code={"no()": False, "bad()": {"throws": "Error: bad\n  at x"}}).tab("c")
    result = await look(tab, {"expect": "no()"}, {"run": "yes()"}, {"run": "bad()"}, {"wait": 5})
    assert not result.ok
    assert how(result) == [
        (False, ""),
        (True, ""),
        (False, "Error: bad"),
        (False, "not done after step 3"),
    ]
    assert [step.number for _size, step in result.failed] == [1, 3, 4]
    assert len(result.sizes[0].pictures) == 1  # how it looked when it went wrong


async def test_a_picture_that_was_taken_after_the_fault_is_enough(bench: Bench) -> None:
    tab = bench.browser(code={"no()": False}).tab("chat-1")
    result = await look(tab, {"expect": "no()"}, {"picture": True})
    assert [picture.step for picture in result.sizes[0].pictures] == [2]


async def test_a_click_waits_until_its_target_is_there_and_still(bench: Bench) -> None:
    spot = {"found": 1, "what": "<button>", "off": False, "cover": ""}
    tab = bench.browser(
        find={
            "Buy": [
                {"found": 0, "known": []},
                {**spot, "x": 1, "y": 1, "cover": "<div#veil>"},
                {**spot, "x": 5, "y": 5},
                {**spot, "x": 9, "y": 9},
                {**spot, "x": 9, "y": 9, "found": 3},
            ]
        }
    ).tab("chat-1")
    result = await look(tab, {"click": "Buy"})
    assert how(result) == [(True, "2 more would fit 'Buy'; the first was taken")]
    events = bench.asked("Input.dispatchMouseEvent")
    assert [(e["type"], e["x"], e["y"]) for e in events] == [
        ("mouseMoved", 9, 9),
        ("mousePressed", 9, 9),
        ("mouseReleased", 9, 9),
    ]


@pytest.mark.parametrize(
    ("spot", "why"),
    [
        ({"found": 0, "known": []}, "Nothing on it can be clicked."),
        ({"found": 1, "what": "<a>", "hidden": True}, "can't be seen"),
        ({"found": 1, "what": "<a>", "x": 1, "y": 1, "off": True}, "switched off"),
        ({"found": 1, "what": "<a>", "x": 1, "y": 1, "cover": "<div>"}, "<div> lies over it"),
    ],
)
async def test_what_cant_be_clicked(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, spot: dict[str, Any], why: str
) -> None:
    monkeypatch.setattr(chrome_check, "TARGET_WITHIN_S", 0.15)
    result = await look(bench.browser(find={"X": [spot]}).tab("chat-1"), {"click": "X"})
    assert not result.ok
    assert why in result.sizes[0].steps[0].message
    assert bench.asked("Input.dispatchMouseEvent") == []


async def test_a_phone_is_tapped_and_keys_are_pressed(bench: Bench, tab: ChromeTab) -> None:
    await look(
        tab,
        {"click": "120, 48.5"},
        {"type": "aé"},
        {"key": "ctrl+shift+K"},
        sizes=[size_from("390x844")],
    )
    taps = bench.asked("Input.dispatchTouchEvent")
    assert [tap["type"] for tap in taps] == ["touchStart", "touchEnd"]
    assert taps[0]["touchPoints"] == [{"x": 120.0, "y": 48.5}]
    keys = bench.asked("Input.dispatchKeyEvent")
    assert [(k["type"], k.get("text"), k["modifiers"]) for k in keys] == [
        ("keyDown", "a", 0),
        ("keyUp", None, 0),
        ("keyDown", "é", 0),
        ("keyUp", None, 0),
        ("rawKeyDown", None, 10),
        ("keyUp", None, 10),
    ]


async def test_a_wait_ends_with_a_selector_or_a_line_that_is_true(bench: Bench) -> None:
    tab = bench.browser(matches=["#ready"], code={"soon()": False}).tab("chat-1")
    assert (await look(tab, {"wait": "#ready"}, {"wait": "done()"})).ok
    result = await look(tab, {"wait": "soon()"}, {"run": "1"}, timeout_s=0.4)
    assert result.broke_off.startswith("The time was up (0.4 s) while waiting for 'soon()'")
    assert how(result) == [(False, "not finished"), (False, "not begun")]


async def test_an_address_that_doesnt_open(tab: ChromeTab) -> None:
    result = await tab.check("http://nobody.test/", sizes=[size_from("390x844")])
    assert not result.ok
    assert result.not_opened == (
        "The page didn't open: nothing answers there. Is its server running? "
        "(net::ERR_CONNECTION_REFUSED)"
    )
    result = await tab.check("http://a.test/missing", steps=[step_from({"run": "1"})])
    assert result.not_opened == "The server answered 404 Not Found."
    assert how(result) == [(True, "")]  # its page is looked at all the same


@pytest.mark.parametrize("asked", ["hello", "", "relative/page.html"])
async def test_what_is_no_address(tab: ChromeTab, asked: str) -> None:
    with pytest.raises(BrowserError) as refused:
        await tab.check(asked)
    assert refused.value.code == "bad_request"


async def test_a_file_that_isnt_there_and_a_folder_that_doesnt_hold_it(
    bench: Bench, tab: ChromeTab, tmp_path: Path
) -> None:
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "shop.html").write_text("x")
    for asked, folder, code, said in (
        (tmp_path / "none.html", None, "not_found", "There is no file"),
        (tmp_path / "site", None, "not_found", "It has shop.html."),
        (tmp_path / "site" / "shop.html", tmp_path / "data", "bad_request", "isn't in the folder"),
    ):
        with pytest.raises(BrowserError, match=said) as refused:
            await tab.check(str(asked), folder=str(folder) if folder else None)
        assert refused.value.code == code
    assert not bench.log.exists()  # and no browser was started for it


async def test_a_page_in_a_hidden_folder_has_an_address_of_its_own(
    bench: Bench, tab: ChromeTab, tmp_path: Path
) -> None:
    drafts = tmp_path / "site" / ".drafts"
    drafts.mkdir(parents=True)
    pages = [drafts.parent / "index.html", drafts / "a.html", drafts / "b.html", drafts / ".c.html"]
    for asked in (*pages, *pages):
        asked.write_text("x")
        await tab.check(str(asked), folder=str(drafts.parent))
    opened = bench.opened()
    assert [unguessed(address) for address in opened[:4]] == [
        "http://site.tst-desk.localhost/index.html",
        "http://site.tst-desk.localhost/.drafts/a.html",
        "http://site.tst-desk.localhost/.drafts/b.html",
        "http://site.tst-desk.localhost/.drafts/.c.html",
    ]
    front, one, two, third = (address.split("/")[2] for address in opened[:4])
    assert one == two and len({front, one, third}) == 3
    assert opened[4:] == opened[:4]
    await tab.check(str(pages[1]))  # nobody gave a wider folder: its own is all it has
    assert unguessed(bench.opened()[-1]) == "http://drafts.tst-desk.localhost/a.html"


async def test_a_link_to_a_hidden_page_says_where_it_leads(
    bench: Bench, tab: ChromeTab, tmp_path: Path
) -> None:
    site = tmp_path / "site"
    built = site / ".output" / "public"
    built.mkdir(parents=True)
    (site / "pages").mkdir()
    (built / "index.html").write_text("x")
    (site / "dist").symlink_to(built)
    (site / "pages" / "shop.html").symlink_to("../.output/public/index.html")
    behind = tmp_path / ".disks" / "one"
    behind.mkdir(parents=True)
    (behind / "index.html").write_text("x")
    (tmp_path / "code").symlink_to(behind)
    page, folder = real(built / "index.html"), str(site)
    for asked, given in (
        (site / "pages" / "shop.html", None),
        (site / "pages" / "shop.html", folder),
        (site / "dist", None),
        (f"{(site / 'dist').as_uri()}/", None),
        (site / "dist", folder),
        (site / "dist" / "index.html", folder),
    ):
        with pytest.raises(BrowserError, match="hidden") as refused:
            await tab.check(str(asked), folder=given)
        assert refused.value.code == "bad_request"
        assert f"is a link to {os.path.dirname(page)}" in refused.value.message
    assert not bench.log.exists()
    # Where nobody gives the folder, a link to one isn't told from a link into one.
    for asked in (tmp_path / "code", tmp_path / "code" / "index.html"):
        with pytest.raises(BrowserError, match=r"is a link to .*hidden") as refused:
            await tab.check(str(asked))
        assert real(asked) in refused.value.message
        assert (await tab.check(real(asked))).ok
    # Its own path is a yes, and where the whole project lies is nobody's secret.
    code = tmp_path / "code"
    for asked, given in ((page, folder), (code / "index.html", code), (code, code)):
        assert (await tab.check(str(asked), folder=str(given))).ok


async def test_the_older_tool_opens_no_link_to_a_hidden_page_either(
    bench: Bench, tmp_path: Path
) -> None:
    """It looks at the link before the folder is worked out, inside the workspace and outside."""
    shop, notes = tmp_path / "shop", tmp_path / ".notes"
    shop.mkdir()
    notes.mkdir()
    (shop / "index.html").write_text("x")
    (notes / "plan.html").write_text("x")
    for folder in (tmp_path, shop):
        (folder / "plan.html").symlink_to(notes / "plan.html")
        (folder / "notes").symlink_to(notes)
    browser = bench.browser()

    async def go(url: str, workspace: Path = shop) -> None:
        chat = SimpleNamespace(id="chat-1", workspace_path=str(workspace))
        await browser_navigate(chat, browser, url=url)

    for folder in (tmp_path, shop):
        for asked in (folder / "plan.html", folder / "notes" / "plan.html"):
            for url in (str(asked), asked.as_uri(), f"{asked.as_uri()}?day=2"):
                with pytest.raises(HandlerRefusal, match=r"is a link to .*hidden"):
                    await go(url)
    assert not bench.log.exists()  # and no browser was started for it
    # Its own path is a yes; so is a workspace that is a link itself.
    await go(str(notes / "plan.html"))
    (tmp_path / ".work").mkdir()
    (shop.rename(tmp_path / ".work" / "shop") / "plan.html").unlink()
    (tmp_path / "code").symlink_to(".work/shop")
    await go(str(tmp_path / "code" / "index.html"), tmp_path / "code")
    assert [unguessed(address) for address in bench.opened()] == [
        "http://notes.tst-desk.localhost/plan.html",
        "http://shop.tst-desk.localhost/index.html",
    ]


async def test_two_folders_of_one_name_have_two_addresses(
    bench: Bench, tab: ChromeTab, tmp_path: Path
) -> None:
    for part in ("a", "b"):
        (tmp_path / part / "site").mkdir(parents=True)
        (tmp_path / part / "site" / "index.html").write_text("x")
        await tab.check(f"{tmp_path / part / 'site' / 'index.html'}?level=2#top")
    opened = bench.opened()
    assert [unguessed(address) for address in opened] == [
        "http://site.tst-desk.localhost/index.html?level=2#top"
    ] * 2
    origins = [address.removesuffix("index.html?level=2#top") for address in opened]
    assert origins[0] != origins[1]
    patterns = {p["urlPattern"] for p in bench.asked("Fetch.enable")[-1]["patterns"]}
    assert patterns == {*(f"{origin}*" for origin in origins), "file:*"}
    # Another chat has other addresses for the same folder.
    other = tab._browser.tab("chat-2")
    await other.check(str(tmp_path / "a" / "site" / "index.html"))
    assert unguessed(bench.opened()[-1]) == "http://site.tst-desk.localhost/index.html"
    assert not bench.opened()[-1].startswith(tuple(origins))


# -- when it goes wrong --------------------------------------------------------


async def test_a_browser_that_dies_is_told_and_started_again(bench: Bench, tab: ChromeTab) -> None:
    result = await tab.check("http://dies.test/")
    assert not result.ok
    assert result.broke_off.startswith("The browser ended.")
    again = await look(tab)
    assert again.ok
    assert again.notes == ["The browser had ended by itself. A new one was started."]
    assert len(bench.starts()) == 2


async def test_a_pipe_that_breaks_ends_the_call(tab: ChromeTab) -> None:
    result = await tab.check("http://garbage.test/")
    assert result.broke_off.startswith("The browser ended.")
    assert (await look(tab)).ok


async def test_a_page_that_crashes_ends_the_call_at_once(tab: ChromeTab) -> None:
    began = time.monotonic()
    result = await look(tab, {"run": "crash()"}, {"run": "1"})
    assert time.monotonic() - began < 10
    assert result.broke_off == "The page crashed."
    assert how(result) == [(False, "not finished"), (False, "not begun")]


async def test_a_page_that_never_loads(tab: ChromeTab) -> None:
    await look(tab)
    result = await tab.check(
        "http://hangs.test/", sizes=[size_from("390x844"), size_from("800x600")], timeout_s=0.3
    )
    assert result.broke_off == "The time was up (0.3 s) while opening the page at 390x844."
    assert "Not looked at: 390x844, 800x600." in result.notes


async def test_a_part_that_never_comes_doesnt_hold_up_the_rest(tab: ChromeTab) -> None:
    await look(tab)  # the start of the browser isn't part of the time below
    result = await tab.check(
        "http://waits.test/",
        steps=[step_from({"run": "1"}), step_from({"picture": True})],
        sizes=[size_from("390x844"), size_from("800x600")],
        timeout_s=3,
    )
    assert result.ok, result
    assert [len(seen.pictures) for seen in result.sizes] == [1, 1]
    for note in result.notes:
        assert note.startswith("The page had not finished loading after ")
        # What a page fetches by itself doesn't keep it from being loaded.
        assert "Still missing: http://waits.test/pic.png." in note
    assert result.notes
    # Known by now: the next call doesn't wait for it once more.
    again = await tab.check(None, steps=[step_from({"run": "1"})] * 3, timeout_s=3)
    assert again.ok and again.notes == []


@pytest.mark.parametrize(("times", "loads", "told"), [(0, 1, 0), (1, 2, 0), (2, 2, 1), (9, 2, 1)])
async def test_a_page_that_wasnt_let_through_to_a_server_here_is_loaded_once_more(
    bench: Bench, tmp_path: Path, times: int, loads: int, told: int
) -> None:
    """Chrome says no now and then although it was told to allow it: no mistake of the page."""
    (tmp_path / "index.html").write_text("<h1>Shop</h1>")
    tab = bench.browser(not_let=times).tab("chat-1")
    small, large = size_from("390x844"), size_from("800x600")
    result = await tab.check(str(tmp_path / "index.html"), sizes=[small])
    assert result.ok and result.notes == []
    assert 1 + len(bench.asked("Page.reload")) == loads
    assert [(e.text, e.count) for e in result.errors] == [
        ("http://127.0.0.1:3000/news: net::ERR_FAILED", 1)
    ] * told
    # What was wrong at one size is still told when the next one is loaded again.
    bench.plan["not_let"] = 0
    tab = bench.browser(not_let=3).tab("chat-2")
    result = await tab.check(str(tmp_path / "index.html"), sizes=[small, large])
    assert [(e.count, e.sizes) for e in result.errors] == [(1, ["390x844"])]


async def test_a_page_from_the_web_isnt_loaded_again(bench: Bench) -> None:
    """Chrome keeps it from the servers of this computer, and that is told."""
    result = await look(bench.browser(not_let=1).tab("chat-1"))
    assert bench.asked("Page.reload") == []
    assert [e.text for e in result.errors] == ["http://127.0.0.1:3000/news: net::ERR_FAILED"]


async def test_nothing_new_for_a_while_is_enough(
    tab: ChromeTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tstd.browser.chrome_page.QUIET_S", 0.2, raising=False)
    began = time.monotonic()
    assert (await tab.check("http://waits.test/", timeout_s=30)).ok
    assert time.monotonic() - began < 10


async def test_a_page_that_no_longer_answers_is_closed(
    bench: Bench, tab: ChromeTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chrome_check, "LAST_PICTURE_S", 0.2)
    other = tab._browser.tab("chat-2")
    await look(other)
    result = await look(tab, {"run": "deaf()"}, timeout_s=1)
    assert "The page no longer answered and was closed." in result.notes
    await until(lambda: len(bench.asked("Target.disposeBrowserContext")) == 1)
    with pytest.raises(BrowserError, match="no page open"):
        await tab.check(None)
    assert (await look(tab)).ok
    assert (await other.check(None)).ok
    assert len(bench.starts()) == 1  # the browser itself answers, and stays


def _pid(bench: Bench) -> int:
    return int([line["pid"] for line in bench.told() if "pid" in line][-1])


async def test_a_browser_that_hangs_is_replaced_for_every_chat(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chrome, "ANSWERS_WITHIN_S", 0.3, raising=False)
    monkeypatch.setattr(chrome_check, "LAST_PICTURE_S", 0.2)
    browser = bench.browser()
    tab, other = browser.tab("chat-1"), browser.tab("chat-2")
    await look(tab)
    await look(other)
    pid = _pid(bench)
    os.kill(pid, signal.SIGSTOP)
    result = await look(tab, timeout_s=0.3)
    assert "The page no longer answered and was closed." in result.notes
    # The next call waits until that is settled, and gets a browser that works.
    assert (await look(tab, timeout_s=8)).ok
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    seen = await look(other)
    assert seen.ok
    assert seen.notes == ["The browser no longer answered and was ended. A new one was started."]
    assert len(bench.starts()) == 2


@pytest.mark.parametrize("address", ["http://a.test/", "http://hangs.test/"])
async def test_whoever_waits_is_told_at_once_that_the_browser_went(
    bench: Bench, address: str
) -> None:
    browser = bench.browser()
    tab, other = browser.tab("chat-1"), browser.tab("chat-2")
    await look(other)
    looking = asyncio.create_task(tab.check(address, steps=[step_from({"wait": 20_000})]))
    await until(lambda: address in bench.opened())
    await asyncio.sleep(0.2)
    os.kill(_pid(bench), signal.SIGKILL)
    result = await asyncio.wait_for(looking, 5)
    went = "It was ended from outside or crashed (SIGKILL)."
    assert result.broke_off == f"The browser ended. {went}"
    # This chat knows why, the other one doesn't yet.
    assert (await look(tab)).notes == ["The browser had ended by itself. A new one was started."]
    assert (await look(other)).notes == [
        f"The browser had ended by itself. {went} A new one was started."
    ]


BLANK = "The page is blank. A script in it failed: TypeError: no root at http://breaks.test/:1:7."


@pytest.mark.parametrize(
    ("url", "shows", "why"),
    [
        ("http://missing.test/", True, "The server answered 404 Not Found."),
        ("http://breaks.test/", False, BLANK),
        ("http://breaks.test/", True, ""),  # it is told, and there is a page to look at
        (WEB, True, ""),
        (WEB, False, ""),
    ],
)
async def test_a_page_that_isnt_there_checks_nothing(
    bench: Bench, tmp_path: Path, url: str, shows: bool, why: str
) -> None:
    """Opened after an edit, or looked at in any other way: the work stays unchecked."""
    bench.plan["shows"] = shows
    browser, chat = bench.browser(), Session(str(tmp_path))
    opened = await browser_navigate(chat, browser, url=url)
    broke = f"script: TypeError: no root ({url}:1:7)"
    assert json.loads(opened).get("errors") == ([broke] if "breaks" in url else None)
    for name, said in [
        ("browser_navigate", opened),
        ("browser_screenshot", await tools.browser_screenshot(chat, browser)),
        ("browser_wait", await tools.browser_wait(chat, browser, timeout_ms=1)),
    ]:
        told = json.loads(said).get("no_page")
        assert told == (f"{why} This look counts as no check." if why else None)
        for checks in (JobChecks(chat), StepChecks(chat)):
            edit = {"path": "app.js", "old_string": "a", "new_string": "b"}
            ran = [("fs_edit", edit, ToolResult("1", "fs_edit", "success", "Edited."))]
            checks.track([*ran, (name, {}, ToolResult("2", name, "success", said))], tmp_path)
            assert checks.unchecked is bool(why)
            assert checks.last == (None if why else "passed")


async def test_an_older_wait_doesnt_report_a_browser_that_went_as_done(
    bench: Bench, tab: ChromeTab
) -> None:
    await tab.navigate(WEB)
    waiting = asyncio.create_task(tab.wait(20_000))
    await asyncio.sleep(0.2)
    os.kill(_pid(bench), signal.SIGKILL)
    with pytest.raises(BrowserError) as refused:
        await asyncio.wait_for(waiting, 5)
    assert refused.value.code == "driver_crash"


async def test_a_dying_browsers_daily_chatter_is_left_out(bench: Bench) -> None:
    line = "[7:7:1228/200000.1:ERROR:dbus/bus.cc:405] Failed to connect to the bus: no address\n"
    fatal = "[7:7:1228/200001.1:FATAL:chrome/x.cc:9] It ran out of paper.\n"
    tab = bench.browser(chatters=line * 30).tab("chat-1")
    assert (await tab.check("http://dies.test/")).broke_off == (
        "The browser ended. Its exit code was 3."
    )
    tab = bench.browser(chatters=line * 30 + fatal + line).tab("chat-1")
    assert (await tab.check("http://dies.test/")).broke_off == (
        "The browser ended. Its exit code was 3. It said: It ran out of paper."
    )


async def test_the_end_doesnt_wait_for_what_never_ends(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tstd.browser.chrome_pipe.END_WITHIN_S", 0.3)
    browser = bench.browser()
    await look(browser.tab("chat-1"))
    browser.keep(asyncio.sleep(3600))
    await asyncio.wait_for(browser.aclose(), 5)


async def test_a_picture_chrome_cant_draw(bench: Bench) -> None:
    tab = bench.browser(no_picture=True).tab("chat-1")
    result = await look(tab, {"picture": True}, {"run": "1"}, sizes=[size_from("99999x99999")])
    assert how(result) == [
        (False, "Chrome could not draw a picture of 99999x99999."),
        (False, "not done after step 1"),
    ]
    assert result.broke_off == ""


async def test_the_last_pages_late_errors_arent_the_next_ones(tab: ChromeTab) -> None:
    await look(tab)
    assert tab._page is not None
    late = {"source": "network", "level": "error", "url": "http://b.test/auth", "text": "401"}
    tab._page.errors.on_event("Log.entryAdded", {"entry": late})
    assert (await look(tab)).errors == []
    tab._page.errors.on_event("Log.entryAdded", {"entry": late})
    assert len((await tab.check(None)).errors) == 1  # going on with that page, they are news


async def test_the_files_of_a_project_are_never_an_old_copy(bench: Bench, tab: ChromeTab) -> None:
    await look(tab)
    assert bench.asked("Network.setCacheDisabled") == [{"cacheDisabled": True}]
    assert bench.asked("Network.setBypassServiceWorker") == [{"bypass": True}]


async def test_stop_in_an_endless_script_closes_the_page(bench: Bench) -> None:
    browser = bench.browser()
    tab, other = browser.tab("chat-1"), browser.tab("chat-2")
    await look(other)
    looking = asyncio.create_task(look(tab, {"run": "while (true) {}"}))
    await until(lambda: any(p["expression"] == "while (true) {}" for p in _evaluated(bench)))
    began = time.monotonic()
    looking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await looking
    assert time.monotonic() - began < 1
    await until(lambda: len(bench.asked("Target.disposeBrowserContext")) == 1)
    with pytest.raises(BrowserError, match="no page open"):
        await tab.check(None)
    assert (await other.check(None)).ok
    assert len(bench.starts()) == 1


def _evaluated(bench: Bench) -> list[dict[str, Any]]:
    return bench.asked("Runtime.evaluate")


async def test_the_engine_closes_while_a_page_is_looked_at(bench: Bench) -> None:
    browser = bench.browser()
    looking = asyncio.create_task(look(browser.tab("chat-1"), {"run": "never()"}))
    await until(lambda: bench.log.exists() and "never()" in bench.log.read_text())
    await browser.aclose()
    assert (await looking).broke_off == "The browser was closed."
    with pytest.raises(BrowserError, match="closing"):
        await look(browser.tab("chat-1"))


async def test_a_browser_that_doesnt_end_is_ended(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tstd.browser.chrome_pipe.END_WITHIN_S", 0.2)
    browser = bench.browser(stays=True)
    await look(browser.tab("chat-1"))
    (pid,) = [line["pid"] for line in bench.told() if "pid" in line]
    await browser.aclose()
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


# -- the older tools -----------------------------------------------------------


async def test_the_older_tools_have_the_side_panels_errors(
    tab: ChromeTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(BrowserError) as refused:
        await tab.click(1, 2)
    assert refused.value.code == "no_tab"
    assert await tab.navigate(WEB) == {"url": WEB, "title": "A", "loading": False}
    with pytest.raises(BrowserError) as refused:
        await tab.navigate("http://nobody.test/")
    assert (refused.value.code, "REFUSED" in refused.value.message) == ("failed", True)
    monkeypatch.setattr("tstd.browser.chrome_tab.LOAD_WITHIN_S", 0.2)
    assert (await tab.navigate("http://hangs.test/"))["loading"] is True
    with pytest.raises(BrowserError) as refused:
        await tab.wait(150, "#never")
    assert refused.value.code == "timeout"
    with pytest.raises(BrowserError) as refused:
        await tab.navigate("http://dies.test/")
    assert refused.value.code == "driver_crash"


def test_a_tab_needs_a_chats_id(bench: Bench) -> None:
    with pytest.raises(BrowserError):
        bench.browser().tab("../x")


async def test_the_older_click_is_a_tap_on_a_phone(bench: Bench, tab: ChromeTab) -> None:
    await look(tab, sizes=[size_from("390x844")])
    await tab.click(5, 6)
    assert [tap["type"] for tap in bench.asked("Input.dispatchTouchEvent")] == [
        "touchStart",
        "touchEnd",
    ]
    await look(tab, sizes=[size_from("800x600")])
    await tab.click(5, 6)
    assert len(bench.asked("Input.dispatchTouchEvent")) == 2


async def test_pause_raises_immediately_when_page_already_crashed() -> None:
    from tstd.browser.chrome_page import ChromePage, PageGone

    run = SimpleNamespace(pipe=SimpleNamespace(give_up=lambda *_a, **_k: None))
    page = ChromePage(run, {})  # type: ignore[arg-type]
    page.on_gone("The page crashed.")
    began = time.monotonic()
    with pytest.raises(PageGone, match=r"The page crashed\."):
        await page.pause(5.0)
    assert time.monotonic() - began < 0.5


async def test_a_page_that_crashes_with_only_inspector_event_is_told_at_once(
    bench: Bench, tab: ChromeTab
) -> None:
    """Chrome may report Page.crash via Inspector.targetCrashed without Target.targetCrashed."""
    await look(tab)
    assert tab._page is not None
    first = tab._page
    first.on_event("other-session", "Inspector.targetCrashed", {})
    assert not first.gone
    asyncio.get_running_loop().call_later(0.1, first.post, "Page.crash")
    began = time.monotonic()
    result = await tab.check(None, steps=[step_from({"wait": 5000})], timeout_s=2.0)
    assert time.monotonic() - began < 1.5
    assert not result.ok
    assert result.broke_off == "The page crashed."
    again = await look(tab)
    assert again.ok
    assert again.notes == ["The page crashed. A new one was started."]
    assert tab._page is not None and tab._page is not first
    assert bench.asked("Inspector.enable") == [{}, {}]
