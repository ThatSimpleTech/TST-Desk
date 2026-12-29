"""What ``browser_read`` returns: a page as text plus its clickable elements (TD-5471).

The page's own script produces the raw value, so the page decides what
it contains. It is validated here and capped again, and anything that
does not fit the schema is refused rather than passed on.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import ConfigDict, Field, ValidationError

from ..clip_text import keep_start
from ..late_model import BaseModel
from .protocol import BrowserError

#: Characters of page text one read returns.
TEXT_CAP = 12_000
#: Elements one read lists.
ELEMENTS_CAP = 200
#: Characters of one element's name.
NAME_CAP = 120
#: The limits handed to the page script, which applies them first.
SCRIPT_LIMITS = {"text": TEXT_CAP, "elements": ELEMENTS_CAP}
#: Downloads one read names, the newest.
DOWNLOADS_SHOWN = 20


class _RawBox(BaseModel):
    model_config = ConfigDict(extra="ignore")

    x: float = 0.0
    y: float = 0.0
    width: float = 0.0
    height: float = 0.0


class _RawElement(BaseModel):
    model_config = ConfigDict(extra="ignore")

    tag: str = ""
    type: str = ""
    role: str = ""
    name: str = ""
    box: _RawBox = Field(default_factory=_RawBox)


class PageView(BaseModel):
    """The viewport in CSS px and how far down the page it is."""

    model_config = ConfigDict(extra="ignore")

    width: int = 0
    height: int = 0
    scroll_y: int = 0
    page_height: int = 0


class PageElement(BaseModel):
    """One clickable element: its number, kind, name and centre point."""

    n: int
    tag: str
    type: str = ""
    role: str = ""
    name: str = ""
    x: int
    y: int
    w: int
    h: int


class PageRead(BaseModel):
    """A read of the page, already capped."""

    url: str
    title: str
    text: str
    text_chars: int
    elements: list[PageElement]
    elements_cut: bool = False
    view: PageView = Field(default_factory=PageView)
    #: Files this tab saved to Downloads, absolute paths, newest last.
    downloads: list[str] = Field(default_factory=list)
    #: What the browser itself has to tell about the page.
    note: str = ""

    @property
    def text_cut(self) -> bool:
        return self.text_chars > len(self.text)


class _RawRead(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str = ""
    title: str = ""
    text: str = ""
    text_chars: int = 0
    elements: list[_RawElement] = Field(default_factory=list)
    view: PageView = Field(default_factory=PageView)


def element_from_box(n: int, raw: dict[str, Any]) -> PageElement:
    """A candidate-shaped node (tag, role, name, box) as a numbered element."""
    item = _RawElement.model_validate(raw)
    box = item.box
    return PageElement(
        n=n,
        tag=item.tag[:40],
        type=item.type[:40],
        role=item.role[:40],
        name=keep_start(item.name, NAME_CAP, ""),
        x=round(box.x + box.width / 2),
        y=round(box.y + box.height / 2),
        w=round(box.width),
        h=round(box.height),
    )


def parse_page_read(raw: object) -> PageRead:
    """Validate and cap what the page script returned.

    Raises:
        BrowserError: ``script_error`` when the value is not a page read,
            which happens when a page replaces the functions it relies on.
    """
    try:
        data = _RawRead.model_validate(raw)
        elements = [
            element_from_box(n, item.model_dump())
            for n, item in enumerate(data.elements[:ELEMENTS_CAP], start=1)
        ]
    except ValidationError as exc:
        raise BrowserError("script_error", "The page's text could not be read.") from exc
    return PageRead(
        url=data.url,
        title=keep_start(data.title, 300, ""),
        text=keep_start(data.text, TEXT_CAP, ""),
        text_chars=max(data.text_chars, len(data.text)),
        elements=elements,
        elements_cut=len(data.elements) > ELEMENTS_CAP,
        view=data.view,
    )


def _kind(element: PageElement) -> str:
    kind = element.tag
    if element.type:
        kind += f"[{element.type}]"
    if element.role and element.role != element.tag:
        kind += f" role={element.role}"
    return kind


def render_page_read(page: PageRead) -> str:
    """The read as the model sees it: plain text, which a cut leaves readable."""
    view = page.view
    lines = [page.url, f"Title: {page.title}"]
    if view.width and view.height:
        lines.append(
            f"View: {view.width}x{view.height} CSS px, scrolled to y={view.scroll_y} "
            f"of {view.page_height}."
        )
    lines.append("")
    if page.text_cut:
        lines.append(f"Text (the first {len(page.text)} of {page.text_chars} characters):")
    else:
        lines.append("Text:")
    lines.append(page.text.strip() or "(no text)")
    lines.append("")
    if page.elements:
        lines.append("Elements in view (number, kind, name, centre x,y, size w x h):")
        lines.extend(
            f"{e.n} {_kind(e)} {json.dumps(e.name, ensure_ascii=False)} {e.x},{e.y} {e.w}x{e.h}"
            for e in page.elements
        )
        if page.elements_cut:
            lines.append(f"More elements are in view; only the first {ELEMENTS_CAP} are listed.")
    else:
        lines.append("No clickable elements in view.")
    if page.downloads:
        shown = page.downloads[-DOWNLOADS_SHOWN:]
        lines.extend(["", "Downloaded by this tab (newest last):", *shown])
        if len(page.downloads) > len(shown):
            lines.append(f"{len(page.downloads) - len(shown)} earlier downloads not listed.")
    if page.note:
        lines.extend(["", page.note])
    return "\n".join(lines)
