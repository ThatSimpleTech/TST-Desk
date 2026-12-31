"""The words of one look at a page: what is asked, and what comes back (TD-5591)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, get_args

from .chrome_errors import PageError
from .chrome_input import parse_key
from .protocol import BrowserError

StepKind = Literal["click", "type", "key", "scroll", "wait", "run", "expect", "picture"]
STEP_KINDS: tuple[StepKind, ...] = get_args(StepKind)

#: A window narrower than this is taken for a phone: touch, and its way of laying out.
PHONE_BELOW = 600

_SIZE = re.compile(r"\s*(\d{2,5})\s*[x\u00d7*,]\s*(\d{2,5})\s*", re.IGNORECASE)


@dataclass(frozen=True)
class Size:
    """The inside of a window in CSS pixels."""

    width: int
    height: int

    def __str__(self) -> str:
        return f"{self.width}x{self.height}"

    @property
    def phone(self) -> bool:
        return self.width < PHONE_BELOW


@dataclass(frozen=True)
class Step:
    """One thing to do. ``value`` as :func:`step_from` describes it."""

    kind: StepKind
    value: Any = None


def size_from(text: str) -> Size:
    """``"390x844"`` as a size.

    Raises:
        BrowserError: ``bad_request`` when it isn't one.
    """
    match = _SIZE.fullmatch(text)
    size = Size(int(match.group(1)), int(match.group(2))) if match else None
    if size is None or not (size.width and size.height):
        raise BrowserError("bad_request", f"{text!r} is no size. Write width x height, as 390x844.")
    return size


def step_from(raw: Mapping[str, Any]) -> Step:
    """One step as the agent writes it: an object with the one thing to do.

    - ``{"click": "Sign in"}``: what is written on it, or a CSS selector, or
      ``"120,48"`` for a point in the window
    - ``{"type": "hello"}``: into the field that has the focus (click it first)
    - ``{"key": "Enter"}``, ``{"key": "ctrl+A"}``
    - ``{"scroll": 600}``: so many pixels down (below 0: up), or what to scroll to
    - ``{"wait": 500}``: milliseconds; ``{"wait": "#ready"}``: until a selector
      matches or a line of code is true
    - ``{"run": "document.title"}``: code; what it gives back is in the result
    - ``{"expect": "document.title === 'Shop'"}``: code that has to be true
    - ``{"picture": true}``: the window, or ``{"picture": "page"}`` from top to bottom

    Raises:
        BrowserError: ``bad_request`` with what is wrong and how it is written.
    """
    kinds = [kind for kind in STEP_KINDS if kind in raw]
    if len(kinds) != 1 or len(raw) != 1:
        raise BrowserError(
            "bad_request",
            f"A step does one thing: an object with one of {', '.join(STEP_KINDS)}. "
            f"This one has {', '.join(map(str, raw)) or 'nothing'}.",
        )
    kind = kinds[0]
    value = raw[kind]
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    text = isinstance(value, str) and bool(value.strip())
    if kind == "picture":
        good = value in (True, "page", "window", "", None)
        value = "page" if value == "page" else "window"
    elif kind == "type":
        good = isinstance(value, str) and value != ""
    elif kind in ("scroll", "wait"):
        good = text or (number and (kind == "scroll" or value >= 0))
    else:
        good = text
    if not good:
        raise BrowserError("bad_request", f"The step {kind!r} can't take {raw[kind]!r}.")
    if kind == "key":
        parse_key(value)  # says at once what is wrong with it
    return Step(kind, value)


@dataclass
class StepResult:
    """How one step went."""

    #: Its place in the list, from 1.
    number: int
    step: Step
    #: Done, and for ``expect`` true.
    ok: bool = True
    #: What ``run`` and ``expect`` gave back: as JSON where it can be, and as text.
    value: Any = None
    text: str = ""
    #: What went wrong, or what is worth knowing though it went well.
    message: str = ""


@dataclass
class Picture:
    """One picture. ``png`` is the file's content."""

    png: bytes
    size: Size
    #: The step that asked for it; None for the one that ends a size.
    step: int | None = None
    whole_page: bool = False
    #: How many pixels of the whole page are missing at its lower end: Chrome
    #: draws no picture higher than 16,384.
    left_out: int = 0


@dataclass
class SizeResult:
    """What was seen in one window size."""

    size: Size
    #: How big the page's content is. Wider than the window means a page that
    #: has to be pushed sideways. Compare with ``size``, not ``innerWidth``.
    content_width: int = 0
    content_height: int = 0
    steps: list[StepResult] = field(default_factory=list)
    pictures: list[Picture] = field(default_factory=list)

    @property
    def too_wide(self) -> bool:
        return self.content_width > self.size.width


@dataclass
class PageCheck:
    """Everything one call has to tell."""

    #: The address the page has at the end, and the file behind it, if any.
    address: str = ""
    file: str = ""
    title: str = ""
    #: Why the page didn't open, or "".
    not_opened: str = ""
    #: Whether a graphics card draws its 3D; None when that isn't known.
    by_card: bool | None = None
    sizes: list[SizeResult] = field(default_factory=list)
    errors: list[PageError] = field(default_factory=list)
    #: Further different errors that were not kept.
    more_errors: int = 0
    #: What else happened: a dialog, a second tab, a saved file, a browser started anew.
    notes: list[str] = field(default_factory=list)
    #: Why it ended early: the time was up, the page or the browser went. Or "".
    broke_off: str = ""

    @property
    def failed(self) -> list[tuple[Size, StepResult]]:
        """The steps that went wrong, false ``expect``s included."""
        return [(seen.size, step) for seen in self.sizes for step in seen.steps if not step.ok]

    @property
    def ok(self) -> bool:
        """The page opened, every step could be done, every ``expect`` was true.

        The page's own errors don't count: they are told, not judged.
        """
        return not (self.not_opened or self.broke_off or self.failed)
