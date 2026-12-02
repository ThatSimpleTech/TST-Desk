"""The Code feed (TD-5440): project cards other tools write, shown live.

A feed is a folder any tool can write: ``cards/<id>.json`` (one project
card each) and ``events.jsonl`` (append-only milestones). TST Desk never
writes it. :func:`read_feed` turns the folder into one ``code_feed``
event; :class:`FeedWatcher` stats the folder every few seconds and calls
back when anything in it changed, so windows and phones see edits
without asking.

Polling rather than a change API: the folder can be anywhere, the
platforms' change APIs differ, and a dozen ``stat`` calls every 2 s is
nothing (same reasoning as the computer-use stop-file watch, TD-5223).

A file that fails to parse is reported in ``problems``, never dropped
silently.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .logging import get_logger
from .protocol import (
    CodeFeed,
    CodeFeedCard,
    CodeFeedEntry,
    CodeFeedEventKind,
    CodeFeedProblem,
    CodeFeedState,
)

log = get_logger("tstd.code_feed")

# How many of the newest events one code_feed carries. The whole file stays
# on disk; this keeps one frame small enough for a phone.
CODE_FEED_EVENTS = 200
POLL_SECONDS = 2.0
CARDS_DIR = "cards"
EVENTS_FILE = "events.jsonl"
DEFAULT_FOLDER = "code-feed"

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_TAIL_BLOCK = 64 * 1024

Fingerprint = tuple[tuple[str, int, int], ...]


def resolve_folder(configured: str, data_dir: Path) -> Path:
    """``code_feed.folder``, or ``code-feed/`` in the data dir when empty."""
    text = configured.strip()
    if not text:
        return data_dir / DEFAULT_FOLDER
    return Path(text).expanduser()


def utc_stamp(value: str) -> str:
    """An ISO-8601 instant with a zone, as UTC ending in ``Z``.

    Raises ValueError for a naive or unparseable time: a feed time with no
    zone would show a different hour on each device.
    """
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"time {value!r} has no zone; write it in UTC ending in Z")
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _CardFile(BaseModel):
    """What ``cards/<id>.json`` holds (format 1). Unknown keys are ignored."""

    model_config = ConfigDict(extra="ignore")

    format: Literal[1]
    id: str
    title: str = Field(min_length=1)
    order: int = 0
    state: CodeFeedState | None = None
    owner: str = ""
    where: str = ""
    now: str = ""
    next: str = ""
    needs_you: str = ""
    updated: str | None = None

    @field_validator("id")
    @classmethod
    def _id_shape(cls, value: str) -> str:
        if not _ID_RE.match(value):
            raise ValueError("id must be 1-64 of a-z, 0-9 and '-', starting with a letter or digit")
        return value

    @field_validator("updated")
    @classmethod
    def _updated_utc(cls, value: str | None) -> str | None:
        return None if value is None or not value.strip() else utc_stamp(value)


class _EventLine(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ts: str
    card: str
    kind: CodeFeedEventKind = "note"
    text: str = Field(min_length=1)
    source: str = ""

    @field_validator("ts")
    @classmethod
    def _ts_utc(cls, value: str) -> str:
        return utc_stamp(value)


def _reason(error: Exception) -> str:
    if isinstance(error, ValidationError):
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "file"
        return f"{where}: {first['msg']}"
    return str(error) or type(error).__name__


def _read_card(path: Path) -> CodeFeedCard:
    raw: Any = json.loads(path.read_text(encoding="utf-8"))
    card = _CardFile.model_validate(raw)
    if card.id != path.stem:
        raise ValueError(f"id {card.id!r} does not match the file name {path.name!r}")
    return CodeFeedCard(**card.model_dump(exclude={"format"}))


def tail_lines(path: Path, want: int) -> list[str]:
    """The last *want* non-empty lines of *path*, oldest first.

    Reads backwards in blocks so a long-lived events file costs the same
    as a short one. A last line with no newline yet is a write in
    progress and is left for the next read.
    """
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        end = handle.tell()
        data = b""
        pos = end
        while pos > 0 and data.count(b"\n") <= want:
            step = min(_TAIL_BLOCK, pos)
            pos -= step
            handle.seek(pos)
            data = handle.read(step) + data
    if not data.endswith(b"\n"):
        cut = data.rfind(b"\n")
        data = data[: cut + 1] if cut >= 0 else b""
    lines = data.split(b"\n")
    if pos > 0:
        lines = lines[1:]  # the first piece may be the tail of a longer line
    text = [line.decode("utf-8", errors="replace").strip() for line in lines]
    return [line for line in text if line][-want:]


def _read_events(path: Path, problems: list[CodeFeedProblem]) -> list[CodeFeedEntry]:
    entries: list[CodeFeedEntry] = []
    bad = 0
    first: str | None = None
    for line in tail_lines(path, CODE_FEED_EVENTS):
        try:
            entries.append(CodeFeedEntry(**_EventLine.model_validate_json(line).model_dump()))
        except (ValidationError, ValueError) as error:
            bad += 1
            first = first or _reason(error)
    if bad:
        noun = "line" if bad == 1 else "lines"
        problems.append(CodeFeedProblem(file=EVENTS_FILE, reason=f"{bad} {noun}: {first}"))
    entries.reverse()
    return entries


def read_feed(folder: Path) -> CodeFeed:
    """The whole feed as one ``code_feed`` event. Blocking: run off the loop."""
    read_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    feed = CodeFeed(folder=str(folder), read_at=read_at)
    if not folder.is_dir():
        return feed
    feed.available = True
    cards_dir = folder / CARDS_DIR
    if cards_dir.is_dir():
        for path in sorted(cards_dir.glob("*.json")):
            try:
                feed.cards.append(_read_card(path))
            except (OSError, ValueError, ValidationError) as error:
                feed.problems.append(
                    CodeFeedProblem(file=f"{CARDS_DIR}/{path.name}", reason=_reason(error))
                )
    feed.cards.sort(key=lambda card: (card.order, card.title.lower(), card.id))
    events = folder / EVENTS_FILE
    if events.is_file():
        try:
            feed.events = _read_events(events, feed.problems)
        except OSError as error:
            feed.problems.append(CodeFeedProblem(file=EVENTS_FILE, reason=_reason(error)))
    return feed


def fingerprint(folder: Path) -> Fingerprint:
    """Name, mtime and size of every file the feed reads. Blocking."""
    marks: list[tuple[str, int, int]] = []
    candidates = [folder / EVENTS_FILE]
    cards_dir = folder / CARDS_DIR
    if cards_dir.is_dir():
        candidates.extend(sorted(cards_dir.glob("*.json")))
    for path in candidates:
        try:
            stat = path.stat()
        except OSError:
            continue
        marks.append((str(path), stat.st_mtime_ns, stat.st_size))
    marks.append((str(folder), int(folder.is_dir()), 0))
    return tuple(marks)


class FeedWatcher:
    """Keeps the latest feed and calls *on_change* when the folder changes.

    *folder* is called on every tick, so a config reload that moves the
    folder is followed without a restart.
    """

    def __init__(
        self,
        folder: Callable[[], Path],
        on_change: Callable[[CodeFeed], Awaitable[None]],
        *,
        interval: float = POLL_SECONDS,
    ) -> None:
        self._folder = folder
        self._on_change = on_change
        self._interval = interval
        self._mark: tuple[Path, Fingerprint] | None = None
        self._feed: CodeFeed | None = None

    async def snapshot(self) -> CodeFeed:
        """The current feed, re-read only when the folder changed."""
        await self._refresh()
        if self._feed is None:  # _refresh always sets it; this narrows the type
            raise RuntimeError("code feed was not read")
        return self._feed

    async def _refresh(self) -> bool:
        folder = self._folder()
        mark = (folder, await asyncio.to_thread(fingerprint, folder))
        if self._feed is not None and mark == self._mark:
            return False
        self._feed = await asyncio.to_thread(read_feed, folder)
        self._mark = mark
        return True

    async def run(self, stop: asyncio.Event) -> None:
        """Poll until *stop* is set. A failed tick is logged and retried.

        The first read only primes the cache: nobody has seen a feed yet,
        so there is no change to push.
        """
        primed = False
        while not stop.is_set():
            try:
                changed = await self._refresh()
                if changed and primed and self._feed is not None:
                    await self._on_change(self._feed)
                primed = True
            except Exception:
                log.exception("code feed: could not read or push the folder")
            await asyncio.sleep(self._interval)
