"""The agent looks at a page it has built, in the person's own browser."""

import asyncio
from pathlib import Path

from wholejobs import Job, call, equal, job, say, todo

BROWSER = Path(__file__).parents[1].joinpath("browser.py").read_text(encoding="utf-8")
STEP = "Write page.html"
SUM = {"expect": "document.body.innerText.includes('Total: 12')"}


async def told(j: Job, what: str) -> None:
    """Wait until the browser has done *what*."""
    file = j.home / "browser.txt"
    async with asyncio.timeout(30):
        while not (file.exists() and what in file.read_text()):  # noqa: ASYNC110 - a file
            await asyncio.sleep(0.02)


@job("A page that isn't as it should be is no work done, and the mended page is.")
async def page_with_a_mistake(j: Job) -> None:
    j.program("google-chrome", BROWSER)
    look = call("browser_check", open="page.html", steps=[SUM])
    j.model.will(
        todo((STEP, "in_progress"), goal="page.html shows the sum"),
        call("fs_write", path="page.html", content="<h1>Total: 10</h1>\n"),
        look,
        # It claims that all is well. The page says otherwise.
        todo((STEP, "done", "I looked at it"), asked="NOT TRUE at 1280x720: 1 expect document."),
        say("Yes, I looked.\n\nThe page is there.", asked="You marked"),
        call("fs_edit", path="page.html", old_string="10", new_string="12", asked="Reopened"),
        look,
        todo((STEP, "done", "the sum is there"), asked="Page: "),
        say("Yes, the page says it.\n\nThe sum is 12.", asked="You marked"),
        call("browser_check", open="page.html", steps=[SUM], asked="Review round 1"),
        say("Goal: met", asked="Page: "),
    )
    window = await j.open_chat()
    end = await window.say("Write a page with the sum.", approving=True)
    equal((end["outcome"], end["needs"]), ("checked", []), "how the turn ended")
    # Nobody sees the page, so it goes with the turn.
    await told(j, "closed the page")
    did = (j.home / "browser.txt").read_text().splitlines()
    pages = ["opened page.html: Total: 10"] + ["opened page.html: Total: 12"] * 2
    equal(did, [*pages, "closed the page"], "what the browser did")


@job("Stop ends a page that never comes to rest, and closes it; the chat goes on.")
async def stop_in_an_endless_page(j: Job) -> None:
    j.program("google-chrome", BROWSER)
    j.put("page.html", "<h1>Round and round</h1>\n")
    j.model.will(
        call("browser_check", open="page.html", steps=[{"run": "while (true) {}"}]),
        say("I am here.", asked="Are you there?"),
    )
    window = await j.open_chat()
    await window.write("Look at page.html.")
    await told(j, "runs without an end")
    await window.stop()
    end = await window.end()
    equal(end["error_code"], "stopped", "how the turn ended")
    await told(j, "closed the page")
    end = await window.say("Are you there?")
    equal((end["error_code"], window.answer()), (None, "I am here."), "the next turn")
