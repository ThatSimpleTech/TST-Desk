"""In-process browser driver for CI (TD-102 / TD-1710).

Scripted pages and a tiny PNG. It never launches Chrome.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .page_read import PageRead, element_from_box
from .protocol import TINY_PNG, BrowserError, GoAction, scripted_hit_node

# TD-711: the mock's default interactive elements — a cancel/confirm pair
# so selection tests have a right answer and a distractor.
_DEFAULT_CANDIDATES: list[dict[str, Any]] = [
    {
        "tag": "button",
        "role": "button",
        "name": "Cancel",
        "attributes": {},
        "box": {"x": 100.0, "y": 100.0, "width": 80.0, "height": 24.0},
    },
    {
        "tag": "button",
        "role": "button",
        "name": "Sign in",
        "attributes": {},
        "box": {"x": 200.0, "y": 100.0, "width": 90.0, "height": 24.0},
    },
]


class MockBrowserDriver:
    """The TD-102 mock path: observe, never start a real browser."""

    def __init__(
        self,
        *,
        pages: dict[str, str] | None = None,
        candidates: list[dict[str, Any]] | None = None,
        crash: bool = False,
        stall: bool = False,
        stands_in: bool = False,
    ) -> None:
        # CU-09: True when this mock is what the app runs on because no real
        # browser is configured or installed. The tools then refuse, saying
        # so, instead of reporting pages that were never opened.
        self.stands_in = stands_in
        self.pages = dict(pages) if pages is not None else {"about:blank": "Blank"}
        # TD-711: scripted interactive elements for candidate selection.
        self.candidates = list(candidates) if candidates is not None else _DEFAULT_CANDIDATES
        self.url = "about:blank"
        self.crash = crash
        self.stall = stall
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.actuations: list[str] = []

    def _guard(self, *, actuating: bool) -> None:
        if self.crash:
            raise BrowserError("driver_crash", "browser driver crashed")
        if actuating and self.stall:
            raise BrowserError("page_stalled", "page did not become ready in time")

    def _record(self, name: str, actuating: bool, **kwargs: Any) -> None:
        self.calls.append((name, kwargs))
        if actuating:
            self.actuations.append(name)

    async def navigate(self, url: str, read_access: str | None = None) -> dict[str, Any]:
        self._guard(actuating=True)
        self._record("navigate", True, url=url, read_access=read_access)
        self.url = url
        title = self.pages.get(url, url)
        return {"url": url, "title": title}

    async def current_url(self) -> str:
        return self.url

    async def go(self, action: GoAction) -> dict[str, Any]:
        self._guard(actuating=True)
        self._record("go", True, action=action)
        return {"url": self.url, "title": self.pages.get(self.url, self.url)}

    async def click(self, x: float, y: float, button: str = "left") -> dict[str, Any]:
        self._guard(actuating=True)
        self._record("click", True, x=x, y=y, button=button)
        return {"clicked": {"x": x, "y": y}, "button": button}

    async def type_text(self, text: str) -> dict[str, Any]:
        self._guard(actuating=True)
        self._record("type", True, chars=len(text))
        return {"typed_chars": len(text)}

    async def keys(
        self, text: str | None = None, key: str | None = None, modifiers: Sequence[str] = ()
    ) -> dict[str, Any]:
        self._guard(actuating=True)
        chars = len(text or "")
        self._record("keys", True, chars=chars, key=key, modifiers=list(modifiers))
        result: dict[str, Any] = {"typed_chars": chars}
        if key:
            result["pressed"] = "+".join([*modifiers, key])
        return result

    async def scroll(self, dx: int = 0, dy: int = 0) -> dict[str, Any]:
        self._guard(actuating=True)
        self._record("scroll", True, dx=dx, dy=dy)
        return {"scrolled": {"dx": dx, "dy": dy}}

    async def screenshot_png(self) -> bytes:
        # Capture is not actuation: a stalled page can still be photographed.
        if self.crash:
            raise BrowserError("driver_crash", "browser driver crashed")
        self._record("screenshot", False)
        return TINY_PNG

    async def wait(self, timeout_ms: int = 1000, selector: str | None = None) -> dict[str, Any]:
        self._guard(actuating=True)
        self._record("wait", True, timeout_ms=timeout_ms, selector=selector)
        return {"waited_ms": timeout_ms, "selector": selector}

    async def hit_test(self, x: float, y: float) -> dict[str, Any]:
        # Observe only: a stalled page can still be inspected.
        if self.crash:
            raise BrowserError("driver_crash", "browser driver crashed")
        self._record("hit_test", False, x=x, y=y)
        return scripted_hit_node(x, y)

    async def extract_candidates(self) -> list[dict[str, Any]]:
        if self.crash:
            raise BrowserError("driver_crash", "browser driver crashed")
        self._record("extract_candidates", False)
        return list(self.candidates)

    async def read_page(self) -> PageRead:
        # Reading is not actuation: a stalled page can still be read.
        if self.crash:
            raise BrowserError("driver_crash", "browser driver crashed")
        self._record("read_page", False)
        title = self.pages.get(self.url, self.url)
        return PageRead(
            url=self.url,
            title=title,
            text=title,
            text_chars=len(title),
            elements=[element_from_box(n, c) for n, c in enumerate(self.candidates, start=1)],
        )

    async def aclose(self) -> None:
        return None
