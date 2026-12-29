"""What a ``browser_check`` counts as, among the checks of a job (TD-5591).

It says itself how it ended (``ToolResult.check_code``). So that a page which failed is
answered by the same page and not by any other, each check goes by its page's name.
"""

from __future__ import annotations

import os
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .browser.address import in_folder

#: The tool's name.
CHECK = "browser_check"
#: The tools that open a page, and which argument says it.
_OPENS = {CHECK: "open", "browser_navigate": "url"}
#: Steps that do something in the page, which nothing but the page may know of.
_ACTS = ("click", "type", "key", "run")


def _steps(arguments: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    steps = arguments.get("steps")
    return [s for s in steps if isinstance(s, Mapping)] if isinstance(steps, list) else []


def acts_in_page(arguments: Mapping[str, Any]) -> bool:
    """Whether the call clicks, types or runs code in the page, and doesn't only look."""
    return any(kind in step for step in _steps(arguments) for kind in _ACTS)


class PageChecks:
    """The name each call goes by, in the order they ran."""

    def __init__(self) -> None:
        self._page = ""
        #: Pages of which something that was expected wasn't true.
        self._untrue: set[str] = set()

    def name(self, tool: str, arguments: Mapping[str, Any], code: int, root: Path | None) -> str:
        """The check that a call of *tool*, which ended with *code*, was.

        Any other tool than ``browser_check`` is its own name; what it opened is the page
        that a later check goes on with. A mere look at a page, however well it went, doesn't
        answer an ``expect`` that wasn't true there: it goes by the tool's name alone.
        """
        asked = arguments.get(_OPENS[tool]) if tool in _OPENS else None
        if isinstance(asked, str) and asked.strip():
            whole = in_folder(asked, root) if root is not None else asked.strip()
            inside = f"{root}{os.sep}" if root is not None else ""
            self._page = whole.removeprefix(inside) or "."
        if tool != CHECK:
            return tool
        if any("expect" in step for step in _steps(arguments)):
            (self._untrue.add if code else self._untrue.discard)(self._page)
        elif not code and self._page in self._untrue:
            return CHECK
        return f"{CHECK} {shlex.quote(self._page)}" if self._page else CHECK
