"""``browser_check``: look at a page that was built, in one call (TD-5591).

The page is opened in the agent's own Chrome at each size, goes through the steps, and what
was seen comes back in one answer: pictures, the page's mistakes and what the agent's code
gave back. The call knows how its check ended (``check_code``): 1 when an ``expect`` isn't
true, a step can't be done or the page doesn't open. The page's own mistakes are told only; a
mere look at a page that stays blank because its script broke counts as no check, though.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..abortable import TurnAborted, call_until_abort
from ..browser import BrowserBackend, BrowserError, PageCheck, agents_chrome
from ..browser.address import in_folder, local_file
from ..browser.chrome_words import Picture, SizeResult, StepResult, size_from, step_from
from ..browser.panel_and_chrome import PanelAndChrome
from ..no_page import say_no_page
from ..screen.frames import persist_screen_frame, save_for_model
from .browser_reach import net_is_off, reached
from .results import HandlerOutput, HandlerRefusal, ToolImage

NOT_HERE = "browser_check needs the agent's own Chrome, and another browser was chosen here."
#: macOS: the page the chat opened last is one of the web.
IN_PANEL = (
    "The open page is in the side panel, where browser_check can't look at it. Give its address."
)
STOPPED = "Stopped while the page was looked at. The page was closed."
NET_OFF = "The network is off in this run: the page got nothing but the files of its folder."
#: How much of a step is said again; the agent wrote it.
_LABEL_CHARS = 100
_NUMBER = re.compile(r"\s*-?\d+(\.\d+)?\s*")


def check_read_path(arguments: Mapping[str, Any]) -> str | None:
    """The file from the disk that the call opens, if it is one."""
    asked = arguments.get("open")
    return local_file(asked) if isinstance(asked, str) and asked.strip() else None


def paths_in(arguments: Mapping[str, Any], workspace: Path) -> dict[str, Any]:
    """*arguments* with paths such as ``dist/index.html`` as those of the *workspace*."""
    given = {k: v for k in ("open", "folder") if isinstance(v := arguments.get(k), str)}
    return {**arguments, **{k: in_folder(v, workspace) for k, v in given.items()}}


async def browser_check(
    session: Any,
    driver: BrowserBackend,
    open: str | None = None,
    folder: str | None = None,
    sizes: Sequence[str] = (),
    steps: Sequence[Mapping[str, Any]] = (),
    timeout_secs: float = 120,
    tool_call_id: str = "",
) -> HandlerOutput:
    chrome = agents_chrome(driver)
    if chrome is None:
        raise HandlerRefusal("unsupported", NOT_HERE)
    chat = str(getattr(session, "id", ""))
    # TD-5592: with the net off, a browser of its own that reaches nothing. The classifier
    # lets such a run open a file of the project only.
    shut = net_is_off(session)
    if shut:
        chrome = chrome.without_net()
    moved = ""
    try:
        if open:
            open, moved = await reached(session, open)
        if isinstance(driver, PanelAndChrome) and not shut:
            # A helper's page is a part of its chat, which the person stops as one.
            await driver.refuse_when_stopped(getattr(session, "parent_id", None) or chat)
            if not open and not driver.is_in_chrome(chat):
                raise BrowserError("no_tab", IN_PANEL)
        tab = chrome.tab(chat)
        look = tab.check(
            open or None,
            folder=folder or None,
            sizes=[size_from(size) for size in sizes],
            steps=[step_from(_with_numbers(step)) for step in steps],
            timeout_s=timeout_secs,
        )
        stops = hasattr(session, "wait_for_turn_abort")
        check = await (call_until_abort(look, session) if stops else look)
    except BrowserError as exc:
        raise HandlerRefusal(exc.code, exc.message) from exc
    except TurnAborted as exc:
        raise HandlerRefusal("stopped", STOPPED) from exc
    if isinstance(driver, PanelAndChrome) and not shut:
        driver.goes_to(chat, chrome=True)
    check.notes += [note for note in (moved, NET_OFF if shut else "") if note]
    pictures = [
        (p, await _saved(session, p, tool_call_id)) for s in check.sizes for p in s.pictures
    ]
    seen = _shown(session, [picture for picture, _ in pictures])
    said = render_check(check, dict((id(p), path) for p, path in pictures), shown=len(seen))
    if check.ok and not _expects(check) and (why := await tab.no_page()):
        said = say_no_page(why, said)  # a blank page whose script broke is no proof of anything
    return HandlerOutput(
        said,
        images=tuple(ToolImage("image/png", picture.png) for picture in seen),
        check_code=0 if check.ok else 1,
    )


def _expects(check: PageCheck) -> bool:
    return any(step.step.kind == "expect" for seen in check.sizes for step in seen.steps)


def _with_numbers(step: Mapping[str, Any]) -> dict[str, Any]:
    """A distance or a time written as text (``"600"``) as the number it is."""
    step = dict(step)
    for kind in ("scroll", "wait"):
        value = step.get(kind)
        if isinstance(value, str) and _NUMBER.fullmatch(value):
            step[kind] = round(float(value))
    return step


async def _saved(session: object, picture: Picture, tool_call_id: str) -> str:
    """Keep *picture* for the window and the agent; where the agent can open it, or ""."""
    frame = await persist_screen_frame(session, picture.png, tool_call_id=tool_call_id or None)
    # A helper's chat has no folder of its own for the window, but it has a scratch folder.
    frame["path"] = frame["path"] or f"{uuid.uuid4().hex}.png"
    return await save_for_model(session, frame, picture.png) or ""


def _shown(session: object, pictures: list[Picture]) -> list[Picture]:
    """Those the model gets to see: the last ones it has room for, as ``fs_read`` counts."""
    if not getattr(session, "tool_vision", False):
        return []
    room = getattr(session, "tool_max_images", -1)
    return pictures if room < 0 else pictures[len(pictures) - min(room, len(pictures)) :]


# -- the answer ------------------------------------------------------------


def render_check(check: PageCheck, saved: Mapping[int, str], *, shown: int) -> str:
    """The answer: what isn't as expected first, and what can be long last."""
    lines = [*_wrong(check), _page(check)]
    for seen in check.sizes:
        lines.append(_size(seen))
    lines += _errors(check)
    lines += [f"Note: {note}" for note in check.notes]
    lines += _pictures(check, saved, shown)
    for seen in check.sizes:
        if seen.steps:
            lines += [f"Steps at {seen.size}:", *(f"  {_step(step)}" for step in seen.steps)]
    return "\n".join(lines)


def _wrong(check: PageCheck) -> list[str]:
    lines = [f"NOT OPENED. {check.not_opened}"] if check.not_opened else []
    if check.broke_off:
        lines.append(f"BROKE OFF. {check.broke_off}")
    for size, step in check.failed:
        if step.message.startswith("not "):  # done, begun or finished: the one before says why
            continue
        what = "NOT TRUE" if step.step.kind == "expect" and not step.message else "NOT DONE"
        lines.append(f"{what} at {size}: {_step(step)}")
    return lines


def _page(check: PageCheck) -> str:
    drawn = {True: "drawn by the graphics card", False: "drawn by software (slow)", None: ""}
    file = f" (the file {check.file})" if check.file else ""
    parts = (f'"{check.title}"' if check.title else "", drawn[check.by_card])
    return ", ".join([f"Page: {check.address or 'none'}{file}", *filter(None, parts)])


def _size(seen: SizeResult) -> str:
    line = f"{seen.size}: content {seen.content_width}x{seen.content_height}"
    if not seen.too_wide:
        return line
    return f"{line}. TOO WIDE: content {seen.content_width} wide, window {seen.size.width}"


def _errors(check: PageCheck) -> list[str]:
    if not check.errors:
        return ["Errors in the page: none."]
    lines = ["Errors in the page:"]
    for error in check.errors:
        times = f" ({error.count} times)" if error.count > 1 else ""
        where = f" at {error.where}" if error.where else ""
        sizes = f" [{', '.join(error.sizes)}]" if len(check.sizes) > 1 and error.sizes else ""
        lines.append(f"- {error.kind}: {error.text}{where}{times}{sizes}")
    if check.more_errors:
        lines.append(f"- and {check.more_errors} more")
    return lines


def _pictures(check: PageCheck, saved: Mapping[int, str], shown: int) -> list[str]:
    every = [picture for seen in check.sizes for picture in seen.pictures]
    if not every:
        return []
    left = len(every) - shown
    if not left:
        lines = ["Pictures, in this order below:"]
    elif shown:
        lines = [f"Pictures (the last {shown} are below, in this order):"]
    else:
        lines = ["Pictures (saved; you get no picture to see here):"]
    for picture in every:
        after = f" after step {picture.step}" if picture.step else ""
        whole = ", the whole page" if picture.whole_page else ""
        less = f", without its last {picture.left_out} pixels" if picture.left_out else ""
        lines.append(f"- {picture.size}{after}{whole}{less}: {saved[id(picture)] or 'not saved'}")
    return lines


def _step(step: StepResult) -> str:
    kind, value = step.step.kind, step.step.value
    if kind == "type":
        value = f"({len(value)} characters)"  # never shown back, as in browser_type
    elif kind == "picture":
        value = "of the whole page" if value == "page" else ""
    label = " ".join(f"{kind} {value}".split())
    if len(label) > _LABEL_CHARS:
        label = label[: _LABEL_CHARS - 1] + "…"
    result = step.text if kind in ("run", "expect") else ""
    if kind == "expect" and step.text:
        result = f"{'true' if step.ok else 'not true'}, it gave {step.text}"
    told = "; ".join(filter(None, (result, step.message))) or ("done" if step.ok else "not done")
    return f"{step.number} {label}: {told}"
