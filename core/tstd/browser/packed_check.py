"""The packed engine looks at a page once: ``tstd --page-check <folder>`` (TD-5591).

Only the packaging job runs it, on each system. Whether the browser is found
there, takes the pipe it is given and reads a page from the disk, and whether
all that is in the package, can't be tried on the computer the app is written on.
What it saw is in ``page-check.json`` in *folder*: the engine has no window to
print to on Windows.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from .chrome import ChromeBrowser
from .chrome_words import size_from, step_from
from .protocol import BrowserError

_PAGE = """<!doctype html><title>Try</title><h1>closed</h1><button>Open</button>
<script type="module">import { word } from "./word.js";
document.querySelector("button").onclick = () =>
  { document.querySelector("h1").textContent = word; };</script>"""


def run(folder: Path) -> int:
    """0 when the page opened, took a click and gave its picture; 1 otherwise."""
    site = folder / "site"
    site.mkdir(parents=True, exist_ok=True)
    (site / "index.html").write_text(_PAGE, encoding="utf-8")
    (site / "word.js").write_text('export const word = "open";\n', encoding="utf-8")
    seen = asyncio.run(_look(folder, site))
    (folder / "page-check.json").write_text(json.dumps(seen, indent=1), encoding="utf-8")
    return 0 if seen["good"] else 1


async def _look(folder: Path, site: Path) -> dict[str, object]:
    browser = ChromeBrowser(folder / "data")
    try:
        info = await browser.describe()
        steps = [
            {"click": "Open"},
            {"expect": "document.querySelector('h1').textContent === 'open'"},
            {"picture": "window"},
        ]
        check = await browser.tab("try").check(
            str(site), sizes=[size_from("800x600")], steps=[step_from(step) for step in steps]
        )
    except BrowserError as exc:
        return {"good": False, "why": exc.message}
    finally:
        await browser.aclose()
    return {
        "good": check.ok and any(seen.pictures for seen in check.sizes),
        "browser": f"{info.name} {info.version}",
        "undone": [step.message or step.text for _, step in check.failed],
        "errors": [error.text for error in check.errors],
        "why": check.not_opened or check.broke_off or "",
    }
