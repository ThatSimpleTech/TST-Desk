"""The folder that a page from the disk can read, known before the person is asked (TD-5591).

A page's scripts read whatever they are served, and can send it anywhere. So the folder
rules judge that folder, not only the file that was named, and the question to the person
names it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .chrome_check import place_of
from .protocol import BrowserError


@dataclass(frozen=True)
class ServedPage:
    """A page from the disk that a call opens, and what the page can read."""

    #: Where the file, or the folder with the page, really lies.
    file: str = ""
    folder: str = ""
    #: Whether hidden files are kept back: the agent's Chrome does that, the others can't.
    hides: bool = False
    #: Hidden places of *folder* that the page has all the same, for it was named there.
    named: tuple[str, ...] = ()
    #: Why it can't be opened, known before anybody is asked about it.
    refused: BrowserError | None = None

    @property
    def reads(self) -> tuple[Path, ...]:
        """What the call reads, for the folder rules."""
        return () if self.refused else (Path(self.file), Path(self.folder))

    @property
    def title(self) -> str:
        """The question to the person."""
        return f"Open {self.file} in the agent's browser"

    @property
    def reason(self) -> str:
        """What a yes to it gives away."""
        can = f"The page can read everything in the folder {self.folder}"
        if not self.hides:
            return f"{can}."
        but = f" other than those in {', '.join(self.named)}" if self.named else ""
        return f"{can}, except hidden files{but}."


def served_by_chrome(address: str, folder: str | None) -> ServedPage | None:
    """What the agent's Chrome serves for *address*; None for a page of the web. Blocking."""
    try:
        place = place_of(address, folder)
    except BrowserError as exc:
        return ServedPage(refused=exc)
    if not place.file:
        return None
    # The page itself, when only its own name is hidden, is no place.
    named = tuple(dict.fromkeys(n if os.path.isdir(n) else place.file for n in place.named))
    return ServedPage(place.file, place.folder, True, named)
