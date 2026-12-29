"""``browser_check`` as the agent calls it: through the gate, the question, the answer (TD-5591).

Chrome is the stand-in of ``test_chrome_driver.py``. What a page really does stands in
``test_chrome_real.py``.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.browser_host import PageHost, fake_host
from tests.test_browser_guardrails import Asked
from tests.test_chrome_driver import Bench, until
from tests.test_chrome_driver import bench as bench
from tests.test_security_suite import SpyWorker, make_dispatcher
from tstd.autonomy import AmbiguousClassifier, Boundary, DecisionClassifier
from tstd.browser import ChromeBrowser, PanelAndChrome, PanelBrowserDriver
from tstd.browser.panel import DO_NOT_RETRY
from tstd.browser.sites import SiteGrants
from tstd.job_checks import JobChecks
from tstd.mock import Script
from tstd.protocol import ScreenFrame
from tstd.session import Session
from tstd.tools.browser import register_browser_handlers
from tstd.tools.browser_check import _with_numbers
from tstd.tools.results import ToolResult

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the stand-in takes its pipes at the descriptors 3 and 4"
)

WEB = "http://a.test/"


class Desk:
    """A chat in a workspace, whose agent has a browser."""

    def __init__(self, folder: Path, backend: ChromeBrowser | PanelAndChrome) -> None:
        self.root = folder / "ws"
        (self.root / "site").mkdir(parents=True)
        (self.root / "site" / "index.html").write_text("<h1>Shop</h1>")
        (folder / "notes").mkdir()
        (folder / "notes" / "plan.html").write_text("<h1>Plan</h1>")
        self.backend = backend
        self.dispatcher = make_dispatcher(self.root)
        register_browser_handlers(
            self.dispatcher, backend, grants=SiteGrants(folder / "sites.json")
        )
        self.dispatcher.approval_handler = self.asked = Asked()
        self.chat = Session(str(self.root))
        self.chat.tool_vision = True

    async def call(self, name: str, /, **arguments: Any) -> ToolResult:
        return await self.dispatcher.dispatch("tc", name, arguments, session=self.chat)

    async def check(self, /, **arguments: Any) -> ToolResult:
        return await self.call("browser_check", **arguments)


@pytest.fixture
def desk(bench: Bench, tmp_path: Path) -> Desk:
    return Desk(tmp_path, bench.browser(code={"isRed": False, "title": "Shop"}))


# -- the answer ------------------------------------------------------------


async def test_what_is_wrong_stands_first_and_the_call_says_that_it_failed(desk: Desk) -> None:
    result = await desk.check(
        open=WEB, sizes=["1280x720", "390x844"], steps=[{"run": "title"}, {"expect": "isRed"}]
    )
    assert (result.status, result.check_code) == ("success", 1)
    lines = result.output.splitlines()
    assert lines[:5] == [
        "NOT TRUE at 1280x720: 2 expect isRed: not true, it gave false",
        "NOT TRUE at 390x844: 2 expect isRed: not true, it gave false",
        'Page: http://a.test/, "A page", drawn by software (slow)',
        "1280x720: content 500x900",
        "390x844: content 500x900. TOO WIDE: content 500 wide, window 390",
    ]
    assert "Errors in the page: none." in lines
    assert "  1 run title: Shop" in lines
    # What went wrong brings a picture of itself; a check with steps that went well none.
    assert len(result.images) == 2
    assert (await desk.check(steps=[{"expect": "title"}])).images == ()


async def test_a_look_brings_a_picture_of_each_size_that_the_agent_can_open_again(
    desk: Desk,
) -> None:
    result = await desk.check(open=WEB, sizes=["1280x720", "390x844"])
    assert result.check_code == 0
    assert [image.mime for image in result.images] == ["image/png"] * 2
    assert "Pictures, in this order below:" in result.output
    paths = [
        line.partition(": ")[2] for line in result.output.splitlines() if line.startswith("- ")
    ]
    assert len(set(paths)) == 2
    for path in paths:
        assert (desk.root / path).read_bytes() == result.images[0].data


async def test_a_model_without_eyes_gets_the_paths_only(desk: Desk) -> None:
    desk.chat.tool_vision = False
    result = await desk.check(open=WEB)
    assert result.images == ()
    assert "Pictures (saved; you get no picture to see here):" in result.output


async def test_no_more_pictures_than_a_prompt_keeps(desk: Desk) -> None:
    desk.chat.tool_max_images = 1
    result = await desk.check(open=WEB, sizes=["1280x720", "390x844"])
    assert len(result.images) == 1
    assert "Pictures (the last 1 are below, in this order):" in result.output


async def test_a_page_that_does_not_open_is_a_failed_check(desk: Desk) -> None:
    for address in ("http://nobody.test/", "http://missing.test/"):
        result = await desk.check(open=address)
        assert result.check_code == 1
        assert result.output.startswith("NOT OPENED. ")


async def test_typed_text_is_told_by_its_length_only(desk: Desk) -> None:
    result = await desk.check(open=WEB, steps=[{"type": "correct horse"}, {"key": "Enter"}])
    assert result.check_code == 0
    assert "correct horse" not in result.output
    assert "  1 type (13 characters): done" in result.output.splitlines()


async def test_numbers_come_as_text_too(desk: Desk) -> None:
    result = await desk.check(open=WEB, steps=[{"wait": "20"}])
    assert result.check_code == 0
    assert "  1 wait 20: done" in result.output
    assert _with_numbers({"scroll": " -300 "}) == {"scroll": -300}
    assert _with_numbers({"scroll": "#end"}) == {"scroll": "#end"}


async def test_a_step_or_a_size_that_is_none_is_refused_before_anything_opens(
    desk: Desk, bench: Bench
) -> None:
    for wrong in ({"steps": [{"click": "Buy", "wait": 5}]}, {"sizes": ["wide"]}):
        result = await desk.check(open=WEB, **wrong)
        assert (result.status, result.error_code) == ("error", "bad_request")
        assert result.check_code is None
    assert not bench.log.exists()


async def test_the_page_stays_open_for_the_next_calls(desk: Desk, bench: Bench) -> None:
    first = await desk.check()
    assert first.error_code == "no_tab"
    await desk.check(open=WEB)
    assert (await desk.check(steps=[{"expect": "title"}])).check_code == 0
    assert (await desk.call("browser_screenshot")).status == "success"
    assert bench.opened() == [WEB]


async def test_stop_ends_the_call_and_closes_the_page(desk: Desk, bench: Bench) -> None:
    going = asyncio.create_task(desk.check(open=WEB, steps=[{"run": "while (true) {}"}]))
    await until(
        lambda: (
            bench.log.exists()
            and any(p["expression"] == "while (true) {}" for p in bench.asked("Runtime.evaluate"))
        )
    )
    desk.chat._stop_turn_event.set()
    result = await going
    assert (result.status, result.error_code) == ("error", "stopped")
    await until(lambda: len(bench.asked("Target.disposeBrowserContext")) == 1)
    assert not desk.backend.has_page(desk.chat.id)  # type: ignore[union-attr]


async def test_the_window_gets_each_picture(desk: Desk, tmp_path: Path) -> None:
    desk.chat.persist_dir = tmp_path / "saved"
    await asyncio.to_thread(desk.chat.persist_dir.mkdir)
    result = await desk.check(open=WEB)
    frames = [e for e in desk.chat.event_log.all_events if isinstance(e, ScreenFrame)]
    assert [frame.tool_call_id for frame in frames] == ["tc"]
    # The agent's own copy has the same name.
    assert frames[0].path is not None and Path(frames[0].path).name in result.output


# -- files, and the question -----------------------------------------------


async def test_a_path_is_one_of_the_workspace_and_its_folder_is_served(
    desk: Desk, bench: Bench
) -> None:
    result = await desk.check(open="site/index.html")
    assert result.check_code == 0 and desk.asked.cards == []
    assert f"(the file {desk.root / 'site' / 'index.html'})" in result.output
    page = desk.backend.tab(desk.chat.id)
    assert [site.folder for site in page._sites.values()] == [str(desk.root / "site")]  # type: ignore[union-attr]
    # A wider folder is asked for by its name in the workspace too.
    await desk.check(open="site/index.html", folder=".")
    assert str(desk.root) in [site.folder for site in page._sites.values()]  # type: ignore[union-attr]
    assert desk.asked.cards == []


@pytest.fixture
def titles(desk: Desk) -> list[tuple[str, str]]:
    """The title and the reason of each question."""
    cards: list[tuple[str, str]] = []

    async def ask(_id: str, _tool: Any, _args: Any, _cls: Any, title: str, reason: str) -> Any:
        cards.append((title, reason))
        return await desk.asked(_id, _tool, _args, _cls, title, reason)

    desk.dispatcher.approval_handler = ask
    return cards


async def test_the_question_names_the_whole_folder_that_the_page_can_read(
    desk: Desk, titles: list[tuple[str, str]], tmp_path: Path
) -> None:
    plan = tmp_path / "notes" / "plan.html"
    title = f"Open {plan} in the agent's browser"
    reads = f"The page can read everything in the folder {tmp_path / 'notes'}, except hidden files."
    assert (await desk.check(open=str(plan))).check_code == 0
    assert (await desk.call("browser_navigate", url=str(plan))).status == "success"
    assert titles == [(title, reads)] * 2
    # A page of the workspace that is served with more than the workspace.
    titles.clear()
    await desk.check(open="site/index.html", folder="..")
    page = f"Open {desk.root / 'site' / 'index.html'} in the agent's browser"
    whole = f"The page can read everything in the folder {tmp_path}, except hidden files."
    assert titles == [(page, whole)]


async def test_a_hidden_page_says_what_it_gets_of_the_hidden(
    desk: Desk, titles: list[tuple[str, str]], tmp_path: Path
) -> None:
    hidden = tmp_path / ".old"
    await asyncio.to_thread(hidden.mkdir)
    await asyncio.to_thread((hidden / "a.html").write_text, "<h1>Old</h1>")
    await desk.check(open=str(hidden / "a.html"), folder=str(tmp_path))
    [(_, reads)] = titles
    assert reads == (
        f"The page can read everything in the folder {tmp_path}, except hidden files other "
        f"than those in {hidden}."
    )


async def test_nobody_is_asked_about_a_page_that_can_not_be_opened(
    desk: Desk, bench: Bench, tmp_path: Path
) -> None:
    missing = await desk.check(open=str(tmp_path / "notes" / "none.html"))
    assert (missing.error_code, desk.asked.cards) == ("not_found", [])
    elsewhere = await desk.check(open=str(tmp_path / "notes" / "plan.html"), folder="site")
    assert (elsewhere.error_code, desk.asked.cards) == ("bad_request", [])
    assert not bench.log.exists()


async def test_with_nobody_there_the_folder_rules_judge_the_folder_too(desk: Desk) -> None:
    """The page lies in the workspace; the folder it would be served from doesn't."""
    desk.dispatcher.approval_handler = None
    assert (await desk.check(open="site/index.html")).check_code == 0
    refused = await desk.check(open="site/index.html", folder="..")
    assert refused.status == "error" and refused.check_code is None
    assert "outside" in refused.output


async def test_browser_asks_puts_the_folder_in_every_question(
    desk: Desk, titles: list[tuple[str, str]]
) -> None:
    boundary = Boundary(workspace_root=desk.root, browser_asks=True)
    desk.dispatcher.classifier = AmbiguousClassifier(
        static=DecisionClassifier(boundary), call_worker=SpyWorker()
    )
    await desk.check(open="site/index.html")
    [(title, reason)] = titles
    assert title == f"Open {desk.root / 'site' / 'index.html'} in the agent's browser"
    assert f"everything in the folder {desk.root / 'site'}, except hidden files." in reason


async def test_a_look_at_a_blank_page_whose_script_broke_checks_nothing(
    desk: Desk, bench: Bench
) -> None:
    async def checks(**arguments: Any) -> JobChecks:
        result = await desk.check(**arguments)
        work = JobChecks(desk.chat)
        edit = {"path": "app.js", "old_string": "a", "new_string": "b"}
        ran = [("fs_edit", edit, ToolResult("1", "fs_edit", "success", "Edited."))]
        work.track([*ran, ("browser_check", arguments, result)], desk.root)
        assert result.output.startswith("no_page: ") is work.unchecked
        assert "- script: TypeError: no root" in result.output
        return work

    bench.plan["shows"] = False
    desk.backend = bench.browser(code={"ready": True})
    register_browser_handlers(desk.dispatcher, desk.backend)
    look = await checks(open="http://breaks.test/")
    assert (look.unchecked, look.last) == (True, None)
    # What the agent expected of it was true, blank or not.
    expected = await checks(open="http://breaks.test/", steps=[{"expect": "ready"}])
    assert (expected.unchecked, expected.last) == (False, "passed")
    bench.plan["shows"] = True
    register_browser_handlers(desk.dispatcher, bench.browser())
    assert (await checks(open="http://breaks.test/")).last == "passed"


# -- macOS: the side panel, and Chrome for pages from the disk --------------


@pytest.fixture
async def mac(bench: Bench, tmp_path: Path) -> AsyncIterator[tuple[Desk, PageHost]]:
    host = PageHost()
    async with fake_host(tmp_path, host) as served:
        panel = PanelBrowserDriver(served.path)
        yield Desk(tmp_path, PanelAndChrome(panel, bench.browser())), host


async def test_pages_from_the_disk_open_in_chrome_and_the_web_in_the_panel(
    mac: tuple[Desk, PageHost], bench: Bench
) -> None:
    desk, host = mac
    file = desk.root / "site" / "index.html"
    shown = json.loads((await desk.call("browser_navigate", url=WEB)).output)
    assert host.urls == {desk.chat.id: WEB} and "in_side_panel" not in shown
    opened = json.loads((await desk.call("browser_navigate", url=str(file))).output)
    assert opened["in_side_panel"] is False
    assert host.urls == {desk.chat.id: WEB}  # the panel stays as it was
    [address] = bench.opened()
    assert ".tst-desk.localhost/site/index.html" in address
    # The other tools act on the page opened last.
    before = len(bench.asked("Page.captureScreenshot"))
    await desk.call("browser_screenshot")
    assert len(bench.asked("Page.captureScreenshot")) == before + 1
    await desk.call("browser_navigate", url="https://b.test/")
    await desk.call("browser_screenshot")
    assert len(bench.asked("Page.captureScreenshot")) == before + 1
    assert host.urls == {desk.chat.id: "https://b.test/"}


async def test_without_a_chrome_the_panel_opens_everything_and_the_question_says_so(
    mac: tuple[Desk, PageHost], bench: Bench, tmp_path: Path
) -> None:
    from tstd.browser.chrome_find import Found

    desk, host = mac
    bench.found = Found(why="none")
    reasons: list[str] = []

    async def ask(*card: Any) -> Any:
        reasons.append(card[-1])
        return await desk.asked(*card)

    desk.dispatcher.approval_handler = ask
    plan = tmp_path / "notes" / "plan.html"
    await desk.call("browser_navigate", url=str(plan))
    assert host.urls == {desk.chat.id: plan.as_uri()}
    # The panel can't keep hidden files back, so the question doesn't promise it.
    assert reasons == [f"The page can read everything in the folder {tmp_path / 'notes'}."]


async def test_a_check_needs_an_address_while_the_panel_is_in_front(
    mac: tuple[Desk, PageHost],
) -> None:
    desk, _ = mac
    await desk.call("browser_navigate", url=WEB)
    refused = await desk.check(steps=[{"run": "title"}])
    assert refused.error_code == "no_tab" and "side panel" in refused.output
    assert (await desk.check(open=WEB)).check_code == 0
    assert (await desk.check(steps=[{"run": "title"}])).check_code == 0


async def test_the_panels_stop_holds_in_chrome_too(
    mac: tuple[Desk, PageHost], bench: Bench
) -> None:
    desk, host = mac
    await desk.call("browser_navigate", url=WEB)
    await desk.check(open="site/index.html")
    host.stopped.add(desk.chat.id)
    opened = bench.opened()
    file = str(desk.root / "site" / "index.html")
    for result in (
        await desk.check(open=file),
        await desk.call("browser_navigate", url=file),
        await desk.call("browser_click", x=1, y=1),
    ):
        assert result.error_code == "stopped" and DO_NOT_RETRY in result.output
    # Not all it was told: the last words about the page before may still be on their way.
    assert bench.opened() == opened != [] and bench.asked("Input.dispatchMouseEvent") == []


async def test_a_signed_in_site_is_asked_about_in_the_panel_only(
    mac: tuple[Desk, PageHost],
) -> None:
    desk, host = mac
    host.password_hosts = ["a.test"]
    await desk.call("browser_navigate", url=WEB)
    assert len(desk.asked.cards) == 1
    # Chrome's profile is an empty one, and so is what a file there can do.
    await desk.check(open="site/index.html")
    await desk.call("browser_click", x=1, y=1)
    await desk.check(open=WEB)
    assert len(desk.asked.cards) == 1


# -- helpers ----------------------------------------------------------------


async def test_a_helper_has_a_page_of_its_own_that_goes_with_it(desk: Desk, bench: Bench) -> None:
    from tests.test_delegate import _bind_runtime
    from tstd.mock import MockProvider
    from tstd.protocol import ToolCall
    from tstd.tools.delegate import run_worker_child

    steps = [{"type": "correct horse"}, {"expect": "title"}]
    asked = json.dumps({"open": "site/index.html", "steps": steps})
    mock = MockProvider(
        sequences={
            "test-worker": [
                Script(kind="tool_call", tool_name="browser_check", tool_arguments=asked),
                Script(kind="text", content="It looks right."),
            ]
        }
    )
    _bind_runtime(desk.chat, desk.dispatcher, mock)
    await desk.check(open=WEB)
    transcript: list[Any] = []
    assert await run_worker_child(parent=desk.chat, task="Look.", transcript=transcript)
    offered = [t.function.name for t in mock.calls[0].tools or [] if t.function is not None]
    assert "browser_check" in offered and "browser_navigate" not in offered
    # Two chats had a page; the helper's is closed, its chat's is open.
    await until(lambda: len(bench.asked("Target.disposeBrowserContext")) == 1)
    assert desk.backend.has_page(desk.chat.id)  # type: ignore[union-attr]
    # CU-08: what it typed is nowhere, neither in its report nor in the log.
    assert "13 characters typed" in str(transcript)
    assert "correct horse" not in str(transcript)
    logged = [e for e in desk.chat.event_log.all_events if isinstance(e, ToolCall)]
    assert logged and "correct horse" not in str(logged)


async def test_a_helper_is_not_offered_a_browser_that_is_not_there(tmp_path: Path) -> None:
    from tests.test_delegate import _bind_runtime
    from tstd.mock import MockProvider
    from tstd.tools.delegate import run_worker_child

    desk = Desk(tmp_path, ChromeBrowser(tmp_path / "data"))
    mock = MockProvider(default=Script(kind="text", content="Done."))
    _bind_runtime(desk.chat, desk.dispatcher, mock)
    await run_worker_child(parent=desk.chat, task="Look.")
    names = [t.function.name for t in mock.calls[0].tools or [] if t.function is not None]
    assert "shell" in names and "browser_check" not in names
