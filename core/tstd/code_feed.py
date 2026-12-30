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

Sizes are capped (see DECISIONS.md, TD-5440 review): each text field, each
card file, each events line, the number of cards and problems, and the
whole frame. Text over a cap is cut with "…" and the cut is listed in
``problems``, so a runaway writer can't stall the daemon or overflow a
paired computer's link. Only regular files inside the folder are read.
"""

from __future__ import annotations

import asyncio
import copy
import errno
import fnmatch
import json
import os
import re
import secrets
import stat
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import ConfigDict, Field, ValidationError, field_validator

from .clip_text import keep_start
from .late_model import BaseModel
from .logging import get_logger, known_secrets_count, redact_secrets, redact_structure
from .protocol import (
    CodeFeed,
    CodeFeedCard,
    CodeFeedEntry,
    CodeFeedEventKind,
    CodeFeedProblem,
    CodeFeedState,
    scrub_wire_json,
)

log = get_logger("tstd.code_feed")

# How many of the newest events one code_feed carries. The whole file stays
# on disk; this keeps one frame small enough for a phone.
CODE_FEED_EVENTS = 200
POLL_SECONDS = 2.0
CARDS_DIR = "cards"
EVENTS_FILE = "events.jsonl"
DEFAULT_FOLDER = "code-feed"

# Size caps (DECISIONS.md, 2026-12-02 TD-5440 review). Characters for text
# fields, bytes for files and the frame.
MAX_CARDS = 100
CARD_FILE_BYTES = 64 * 1024
EVENT_LINE_BYTES = 16 * 1024
SHORT_FIELD_CHARS = 200  # title, owner, source
LONG_FIELD_CHARS = 4000  # where, now, next, needs_you
EVENT_TEXT_CHARS = 2000
MAX_PROBLEMS = 20
PROBLEM_CHARS = 300
FRAME_BYTES = 4 * 1024 * 1024

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_TAIL_BLOCK = 64 * 1024
#: A newline count no read reaches: the second pass reads on to the budget or the start.
_READ_THE_REST = 1 << 62
_CUT = "…"
_SHORT_FIELDS = ("title", "owner")
_LONG_FIELDS = ("where", "now", "next", "needs_you")

Fingerprint = tuple[tuple[str, int, int], ...]


def resolve_folder(configured: str, data_dir: Path) -> Path:
    """``code_feed.folder``, or ``code-feed/`` in the data dir when empty."""
    text = configured.strip()
    if not text:
        return data_dir / DEFAULT_FOLDER
    return Path(text).expanduser()


class FeedError(ValueError):
    """Why a card or line can't be read, in words TST Desk wrote itself.

    A problem reason never echoes a value from the folder (TD-5445): a bad field
    can hold anything, a private key included, and the scrubber can miss part of
    one. Raise this with fixed text only. Besides this class's text, :func:`_reason`
    shows only field names, fixed words per validation error, the OS's own error
    text and json's fixed messages.
    """


#: Fixed words for the two errors that used to stop the whole feed (TD-5448).
_OUT_OF_RANGE = "out of range"
_TOO_DEEP = "too deeply nested"


def utc_stamp(value: str) -> str:
    """An ISO-8601 instant with a zone, as UTC ending in ``Z``.

    Raises FeedError for a naive or unparseable time: a feed time with no
    zone would show a different hour on each device.
    """
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise FeedError("isn't an ISO-8601 time") from None
    if parsed.tzinfo is None:
        raise FeedError("has no zone; write it in UTC ending in Z")
    try:
        in_utc = parsed.astimezone(UTC)
    except OverflowError:  # year 1 east of UTC, or 9999 west of it (TD-5448)
        raise FeedError(_OUT_OF_RANGE) from None
    return in_utc.strftime("%Y-%m-%dT%H:%M:%SZ")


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
            raise FeedError("must be 1-64 of a-z, 0-9 and '-', starting with a letter or digit")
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


class _Problems:
    """``problems``, capped: past MAX_PROBLEMS one line says how many more."""

    def __init__(self) -> None:
        self.items: list[CodeFeedProblem] = []
        self.more = 0

    def add(self, file: str, reason: str) -> None:
        if len(self.items) < MAX_PROBLEMS:
            # Redacted here, so the wire's scrub leaves the frame the size _fit_frame measured.
            self.items.append(
                CodeFeedProblem(
                    file=redact_secrets(file), reason=_clip(redact_secrets(reason), PROBLEM_CHARS)
                )
            )
        else:
            self.more += 1

    def done(self) -> list[CodeFeedProblem]:
        if self.more:
            noun = "problem" if self.more == 1 else "problems"
            self.items.append(CodeFeedProblem(file="", reason=f"and {self.more} more {noun}"))
        return self.items


def _clip(text: str, limit: int) -> str:
    return keep_start(text, limit, _CUT)


#: What a validation error says, by its type: never pydantic's own message, which
#: may quote the value (TD-5445). Anything else "isn't valid".
_INVALID: Final[dict[str, str]] = {
    "missing": "is missing",
    "string_type": "isn't text",
    "string_too_short": "is empty",
    "int_type": "isn't a whole number",
    "int_parsing": "isn't a whole number",
    "int_from_float": "isn't a whole number",
    "literal_error": "isn't one of the allowed values",
    "enum": "isn't one of the allowed values",
    "json_invalid": "isn't valid JSON",
    "json_type": "isn't valid JSON",
    "finite_number": "isn't a finite number",
    "int_parsing_size": "is too big a number",
    "model_type": "isn't a JSON object",
    "model_attributes_type": "isn't a JSON object",
    "dict_type": "isn't a JSON object",
}


#: json's messages, by their fixed start (json.decoder / json.scanner).
_JSON_MESSAGES: Final[tuple[str, ...]] = (
    "Expecting value",
    "Expecting property name enclosed in double quotes",
    "Expecting ':' delimiter",
    "Expecting ',' delimiter",
    "Unterminated string starting at",
    "Invalid control character",
    "Invalid \\uXXXX escape",
    "Invalid \\escape",
    "Extra data",
    "Illegal trailing comma before end of array",
    "Illegal trailing comma before end of object",
)


def _fit(text: str, limit: int) -> tuple[str, bool]:
    """*text* within *limit*, and whether it had to be cut.

    Text over the limit is scrubbed BEFORE it is cut: a secret split by the cut is no
    longer one the scrubber knows, and its first part would show (TD-5444). Text that
    fits is left to read_feed's scrub of the whole feed, so it is scrubbed once.
    """
    if len(text) <= limit:
        return text, False
    text = redact_secrets(text)
    if len(text) <= limit:
        return text, False
    return _clip(text, limit), True


def _reason(error: Exception) -> str:
    """Why a file could not be read: which field and what's wrong, never a value
    from the folder (TD-5445), and no path (TD-5440 review 4)."""
    if isinstance(error, ValidationError):
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        own = first.get("ctx", {}).get("error")
        if isinstance(own, FeedError):
            what = str(own)
        elif first["type"] == "json_invalid" and "recursion limit" in first["msg"]:
            what = _TOO_DEEP  # pydantic's own JSON reader stops at its nesting limit
        else:
            what = _INVALID.get(first["type"], "isn't valid")
        return f"{where}: {what}" if where else what
    if isinstance(error, OverflowError):
        return _OUT_OF_RANGE
    if isinstance(error, RecursionError):
        return _TOO_DEEP
    if isinstance(error, OSError):
        # An OSError's str() carries the absolute path; its strerror doesn't.
        return error.strerror or type(error).__name__
    if isinstance(error, FeedError):
        return str(error)
    if isinstance(error, json.JSONDecodeError):
        # json's own fixed words, and where; never the rest of its message, which can
        # quote the characters it means ("Invalid \\escape: 'x'").
        what = next((m for m in _JSON_MESSAGES if error.msg.startswith(m)), "isn't valid JSON")
        return f"{what}: line {error.lineno} column {error.colno}"
    if isinstance(error, UnicodeDecodeError):
        return "isn't UTF-8 text"
    return type(error).__name__


_LOOP = "a symlink loop"


def _loop_or(error: OSError) -> Exception:
    """A symlink loop reads the same on every Python; any other OSError is itself."""
    return FeedError(_LOOP) if error.errno == errno.ELOOP else error


def _open_regular(path: Path, root: Path, max_bytes: int | None) -> int:
    """A read-only fd for *path*: a regular file inside *root*, under *max_bytes*.

    Opened non-blocking and checked on the fd, so a FIFO or device named
    like a card can't hang the read, and a symlink that leads out of the
    feed folder is refused (TD-5440 review 3).
    """
    try:
        # Strict, so a loop is named a loop on every Python: 3.13+ resolve() leaves a loop half
        # resolved, which may point outside the folder, and names it only when strict.
        resolved = path.resolve(strict=True)
    except RuntimeError:
        # Python 3.11/3.12 raise RuntimeError on a symlink loop.
        raise FeedError(_LOOP) from None
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise FeedError(_LOOP) from None
        try:
            resolved = path.resolve()  # e.g. a link to nothing: checked and opened as before
        except RuntimeError:
            # A link through a missing folder to a loop (missing/../loop): strict
            # resolve fails on the missing part, and 3.11/3.12 name the loop here.
            raise FeedError(_LOOP) from None
    if not resolved.is_relative_to(root):
        raise FeedError("points outside the feed folder")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(resolved, flags)
    except OSError as error:
        # Python 3.13+ resolve() leaves a loop in place, and opening it fails with ELOOP.
        raise _loop_or(error) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise FeedError("not a regular file")
        if max_bytes is not None and info.st_size > max_bytes:
            raise FeedError(f"larger than {max_bytes // 1024} KiB")
    except BaseException:
        os.close(fd)
        raise
    return fd


def _shown_name(name: str) -> str:
    """A file name as a frame can carry it: bytes that aren't UTF-8 show as U+FFFD.

    Linux allows any bytes in a name, and Python keeps the bad ones as lone
    surrogates, which stopped the whole feed when the frame was sized (TD-5448).
    """
    return os.fsencode(name).decode("utf-8", "replace")


def _read_card(path: Path, root: Path) -> tuple[CodeFeedCard, list[str]]:
    """The card, and the names of any fields cut to their cap."""
    with os.fdopen(_open_regular(path, root, CARD_FILE_BYTES), "rb") as handle:
        text = handle.read(CARD_FILE_BYTES + 1).decode("utf-8")
    try:
        raw: Any = json.loads(text)
    except json.JSONDecodeError:
        raise
    except ValueError:  # Python's cap on integer digits; its message quotes nothing useful
        raise FeedError("holds a number too long to read") from None
    except RecursionError:  # json nests deeper than Python's stack (TD-5448)
        raise FeedError(_TOO_DEEP) from None
    card = _CardFile.model_validate(raw)
    if card.id != path.stem:
        raise FeedError("id does not match the file name")
    fields = card.model_dump(exclude={"format"})
    for name, value in fields.items():
        # JSON can spell a lone surrogate (\udfff) that no UTF-8 frame can carry;
        # it would stop the whole feed when the frame is sized (TD-5448).
        if isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise FeedError(f"{name}: isn't UTF-8 text") from None
    cut: list[str] = []
    for name in _SHORT_FIELDS + _LONG_FIELDS:
        limit = SHORT_FIELD_CHARS if name in _SHORT_FIELDS else LONG_FIELD_CHARS
        fields[name], was_cut = _fit(fields[name], limit)
        if was_cut:
            cut.append(name)
    return CodeFeedCard(**fields), cut


def tail_lines(path: Path, want: int, *, root: Path | None = None) -> list[str]:
    """The last *want* non-empty lines of *path*, oldest first (see _tail)."""
    return _tail(path, want, root=root)[0]


def _tail_budget(want: int) -> int:
    """Bytes a tail may read: *want* lines of EVENT_LINE_BYTES, each with its newline, plus the
    newline before the first one (which shows where it starts)."""
    return max(want, 1) * (EVENT_LINE_BYTES + 1) + 1


def _mib(size: int) -> str:
    """*size* bytes in MiB to a thousandth: 3,277,001 B is "3.125 MiB", not "3 MiB"."""
    return f"{size / (1024 * 1024):.3f}".rstrip("0").rstrip(".") + " MiB"


def _tail(path: Path, want: int, *, root: Path | None = None) -> tuple[list[str], bool]:
    """The last *want* non-empty lines of *path*, oldest first, and whether
    the byte budget stopped the read first (so older lines were left out).

    Reads backwards in blocks, keeping them in a list and joining them once
    per pass, so the cost is linear in what is read; it stops after *want*
    lines or ``_tail_budget(want)`` bytes, so one huge line can't stall it.
    Blank lines take no place: when they did, it reads on for more. A last
    line with no newline yet is a write in progress, left for the next read.
    Lines keep
    their spaces (only a CR is taken off), so the caller measures a line as
    written; one longer than EVENT_LINE_BYTES is dropped by the caller.
    """
    budget = _tail_budget(want)
    fd = _open_regular(path, root if root is not None else path.parent.resolve(), None)
    with os.fdopen(fd, "rb") as handle:
        pos = handle.seek(0, os.SEEK_END)
        blocks: list[bytes] = []
        newlines = 0
        read = 0
        need = want
        while True:
            while pos > 0 and newlines <= need and read < budget:
                step = min(_TAIL_BLOCK, pos)
                pos -= step
                handle.seek(pos)
                block = handle.read(step)
                blocks.append(block)
                newlines += block.count(b"\n")
                read += step
            data = b"".join(reversed(blocks))
            if not data.endswith(b"\n"):
                cut = data.rfind(b"\n")
                data = data[: cut + 1] if cut >= 0 else b""
            lines = data.split(b"\n")
            if pos > 0:
                lines = lines[1:]  # the first piece may be the tail of a longer line
            text = [line.decode("utf-8", errors="replace").rstrip("\r") for line in lines]
            kept = [line for line in text if line.strip()][-want:]
            exhausted = read >= budget
            if len(kept) >= want or pos == 0 or exhausted:
                break
            # Blank lines took places: read the rest of the budget in one go, so
            # there are at most two passes (one more block per pass re-joined and
            # re-decoded everything read so far: quadratic on a file of blank lines).
            need = _READ_THE_REST
    budget_cut = pos > 0 and exhausted and len(kept) < want
    return kept, budget_cut


def _read_events(path: Path, root: Path, problems: _Problems) -> list[CodeFeedEntry]:
    entries: list[CodeFeedEntry] = []
    bad = 0
    long = 0
    cut = 0
    first: str | None = None
    lines, budget_cut = _tail(path, CODE_FEED_EVENTS, root=root)
    if budget_cut:
        budget = _mib(_tail_budget(CODE_FEED_EVENTS))
        problems.add(EVENTS_FILE, f"read stopped after its last {budget}; older lines left out")
    for line in lines:
        if len(line.encode("utf-8")) > EVENT_LINE_BYTES:
            long += 1
            continue
        try:
            fields = _EventLine.model_validate_json(line).model_dump()
        except (ValidationError, ValueError, OverflowError, RecursionError) as error:
            bad += 1
            first = first or _reason(error)
            continue
        fields["text"], text_cut = _fit(fields["text"], EVENT_TEXT_CHARS)
        fields["source"], source_cut = _fit(fields["source"], SHORT_FIELD_CHARS)
        if text_cut or source_cut:
            cut += 1
        fields["card"], _ = _fit(fields["card"], 64)
        entries.append(CodeFeedEntry(**fields))
    if bad:
        noun = "line" if bad == 1 else "lines"
        problems.add(EVENTS_FILE, f"{bad} {noun}: {first}")
    if long:
        noun = "line" if long == 1 else "lines"
        problems.add(EVENTS_FILE, f"{long} {noun} over {EVENT_LINE_BYTES // 1024} KiB left out")
    if cut:
        noun = "line" if cut == 1 else "lines"
        problems.add(EVENTS_FILE, f"{cut} {noun} cut to {EVENT_TEXT_CHARS:,} characters")
    entries.reverse()
    return entries


def _wire_bytes(feed: CodeFeed) -> int:
    """The frame's size as it goes out: ``scrub_wire_json`` writes it with ``json.dumps``'
    default separators (", " and ": "), and it is sent as UTF-8. Exact once the feed and its
    problems are redacted (read_feed, _Problems.add): the scrub then changes nothing."""
    return len(json.dumps(feed.model_dump(mode="json"), ensure_ascii=False).encode("utf-8"))


def _fit_frame(feed: CodeFeed, problems: _Problems) -> None:
    """Drop the oldest events, then the last cards, until the frame fits FRAME_BYTES.

    Measured in UTF-8 bytes as it goes on the wire, problems list included: once
    anything is dropped, with room for the lines saying so (TD-5443).
    """
    events_before, cards_before = len(feed.events), len(feed.cards)
    limit = f"{FRAME_BYTES // (1024 * 1024)} MiB"

    def events_line(count: int) -> str:
        return f"{count} oldest milestones left out to keep it under {limit}"

    def cards_line(count: int) -> str:
        return f"{count} cards left out to keep it under {limit}"

    def frame_bytes(*, room: bool) -> int:
        trial = copy.deepcopy(problems)
        if room:  # the widest lines this could add
            trial.add(EVENTS_FILE, events_line(events_before))
            trial.add(CARDS_DIR, cards_line(cards_before))
        feed.problems = trial.done()
        try:
            return _wire_bytes(feed)
        finally:
            feed.problems = []

    if frame_bytes(room=False) <= FRAME_BYTES:
        return
    size = frame_bytes(room=True)
    dropped_events = dropped_cards = 0
    while size > FRAME_BYTES and feed.events:
        feed.events.pop()
        dropped_events += 1
        if dropped_events % 16 == 0 or not feed.events:
            size = frame_bytes(room=True)
    while size > FRAME_BYTES and feed.cards:
        feed.cards.pop()
        dropped_cards += 1
        size = frame_bytes(room=True)
    if dropped_events:
        problems.add(EVENTS_FILE, events_line(dropped_events))
    if dropped_cards:
        problems.add(CARDS_DIR, cards_line(dropped_cards))


def _card_paths(cards_dir: Path) -> list[Path]:
    """The ``*.json`` entries of ``cards/``, as ``glob`` lists them; none if it's missing.

    Listed with scandir, not glob: 3.11's glob drops an unreadable folder's
    error, and the cards would be gone with no reason given (TD-5448 re-review).
    """
    try:
        with os.scandir(cards_dir) as entries:
            names = [entry.name for entry in entries if fnmatch.fnmatchcase(entry.name, "*.json")]
    except FileNotFoundError:
        return []
    except NotADirectoryError:
        raise FeedError("not a folder") from None
    except OSError as error:
        raise _loop_or(error) from None
    return sorted(cards_dir / name for name in names)


def read_feed(folder: Path) -> CodeFeed:
    """The whole feed as one ``code_feed`` event. Blocking: run off the loop."""
    read_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    feed = CodeFeed(folder=str(folder), read_at=read_at)
    problems = _Problems()
    # A path check can raise too (a symlink to a name too long, a folder with no
    # execute bit): that is the folder's, the cards folder's or the events file's
    # problem, never the whole feed's (TD-5448 re-review).
    try:
        if not folder.is_dir():
            return feed
        root = folder.resolve()
    except OSError as error:
        problems.add(".", _reason(error))
        feed.problems = problems.done()
        return feed
    feed.available = True
    cards_dir = folder / CARDS_DIR
    try:
        paths = _card_paths(cards_dir)
    except (OSError, FeedError) as error:
        problems.add(CARDS_DIR, _reason(error))
        paths = []
    for path in paths[:MAX_CARDS]:
        name = f"{CARDS_DIR}/{_shown_name(path.name)}"
        try:
            card, cut = _read_card(path, root)
        # One card never stops the feed: any error a card's content can cause
        # is that card's problem (TD-5448).
        except (OSError, ValueError, ValidationError, OverflowError, RecursionError) as error:
            problems.add(name, _reason(error))
            continue
        feed.cards.append(card)
        if cut:
            problems.add(name, f"cut to fit: {', '.join(cut)}")
    if len(paths) > MAX_CARDS:
        extra = len(paths) - MAX_CARDS
        problems.add(CARDS_DIR, f"{extra} cards past the first {MAX_CARDS} left out")
    feed.cards.sort(key=lambda card: (card.order, card.title.lower(), card.id))
    events = folder / EVENTS_FILE
    try:
        if events.exists() or events.is_symlink():
            feed.events = _read_events(events, root, problems)
    except (OSError, ValueError, OverflowError, RecursionError) as error:
        problems.add(EVENTS_FILE, _reason(error))
    # Redacted once here, so the wire's scrub (scrub_wire_json) leaves the frame the size
    # _fit_frame measures: redaction can lengthen text ("ab://a@" -> "ab://[REDACTED]@").
    feed = CodeFeed.model_validate(redact_structure(feed.model_dump(mode="json")))
    _fit_frame(feed, problems)
    feed.problems = problems.done()
    return feed


def for_peer(feed: CodeFeed) -> CodeFeed:
    """The feed as a phone or another computer gets it: no local folder path."""
    return feed.model_copy(update={"folder": ""})


def wire_frame(feed: CodeFeed) -> str:
    """*feed* as one ``code_feed`` frame, scrubbed as it is sent (TD-5440). Blocking."""
    return scrub_wire_json(feed.model_dump_json())


# ── Versions and deltas (TD-5442) ─────────────────────────────────────────
#
# A push used to carry the whole feed: at a 2 s write cadence and a 138 KB feed, about 250 MB
# an hour per phone. Each feed now has a version, and a client that holds one gets only what
# changed since it.

#: How many recent versions a delta can start from (a client further behind gets the whole
#: feed). A hub asks every 30 s and the folder may change every 2 s: 15 versions between two
#: asks, plus the reads windows and phones cause. Only comparison keys are kept per version,
#: and a key unchanged between versions is the same string, so this costs about one feed.
DELTA_HISTORY = 64


@dataclass(frozen=True)
class _Version:
    rev: str
    card_ids: tuple[str, ...]
    cards: tuple[str, ...]  # each card's content as compared, by position
    card_revs: tuple[int | None, ...]
    events: tuple[str, ...]  # the milestone list as compared
    secrets: int  # how many secrets the scrubber knew when this version was made


def _card_key(card: CodeFeedCard) -> str:
    return json.dumps(
        card.model_dump(mode="json", exclude={"rev"}), sort_keys=True, ensure_ascii=False
    )


def _event_key(entry: CodeFeedEntry) -> str:
    return json.dumps(entry.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)


def _rest_key(feed: CodeFeed) -> str:
    """What else a feed says besides its cards and events (not read_at: every read changes it)."""
    rest = feed.model_dump(mode="json", include={"folder", "available", "problems", "unsupported"})
    return json.dumps(rest, sort_keys=True, ensure_ascii=False)


def _unique(ids: tuple[str, ...] | list[str]) -> bool:
    return len(set(ids)) == len(ids)


def _version_of(feed: CodeFeed, secrets: int = 0) -> _Version:
    return _Version(
        rev=feed.rev or "",
        card_ids=tuple(c.id for c in feed.cards),
        cards=tuple(_card_key(c) for c in feed.cards),
        card_revs=tuple(c.rev for c in feed.cards),
        events=tuple(_event_key(e) for e in feed.events),
        secrets=secrets,
    )


class FeedVersions:
    """Stamps each feed read with a version and makes deltas from recent ones."""

    def __init__(self) -> None:
        self.epoch = secrets.token_hex(4)  # a restarted daemon's versions never match an old one's
        self._n = 0
        self._history: deque[_Version] = deque(maxlen=DELTA_HISTORY)
        self._current: CodeFeed | None = None
        self._rest = ""

    @property
    def current(self) -> CodeFeed | None:
        return self._current

    def stamp(self, feed: CodeFeed) -> CodeFeed:
        """*feed* with its versions. Unchanged content keeps the last version (and its feed)."""
        last = self._history[-1] if self._history else None
        shared: dict[str, str] = {}
        if last is not None:
            shared = {k: k for k in last.cards}
            shared.update({k: k for k in last.events})
        cards = tuple(shared.get(k, k) for k in (_card_key(c) for c in feed.cards))
        events = tuple(shared.get(k, k) for k in (_event_key(e) for e in feed.events))
        ids = tuple(c.id for c in feed.cards)
        rest = _rest_key(feed)
        if (
            last is not None
            and self._current is not None
            and cards == last.cards
            and ids == last.card_ids
            and events == last.events
            and rest == self._rest
        ):
            return self._current
        self._n += 1
        n = self._n
        # A card keeps its version while its content is unchanged. Ids are matched only when they
        # are unique: two cards can read the same after redaction, and each still shows (TD-5448).
        old: dict[str, tuple[str, int | None]] = {}
        if last is not None and _unique(last.card_ids):
            old = {
                cid: (key, rev)
                for cid, key, rev in zip(last.card_ids, last.cards, last.card_revs, strict=True)
            }
        revs = []
        for cid, key in zip(ids, cards, strict=True):
            kept = old.get(cid)
            revs.append(
                kept[1] if kept is not None and kept[0] == key and kept[1] is not None else n
            )
        events_rev = (
            self._current.events_rev
            if self._current is not None and last is not None and events == last.events
            else n
        )
        stamped = feed.model_copy(
            update={
                "rev": f"{self.epoch}.{n}",
                "events_rev": events_rev,
                "cards": [
                    c.model_copy(update={"rev": r}) for c, r in zip(feed.cards, revs, strict=True)
                ],
            }
        )
        self._history.append(
            _Version(stamped.rev or "", ids, cards, tuple(revs), events, known_secrets_count())
        )
        self._current = stamped
        self._rest = rest
        return stamped

    def delta(self, since: str | None) -> CodeFeed | None:
        """What changed since version *since*; None when *since* is not a recent version, or a
        secret was registered since it was made (a client may hold text scrubbed without it: it
        gets the whole feed, scrubbed again)."""
        if not since or self._current is None:
            return None
        old = next((v for v in self._history if v.rev == since), None)
        if old is None or old.secrets != known_secrets_count():
            return None
        return _delta_from(old, self._current)


def _delta_from(old: _Version, new: CodeFeed) -> CodeFeed | None:
    ids = [c.id for c in new.cards]
    if not _unique(old.card_ids) or not _unique(ids):
        return None  # a delta names cards by id: with two alike, send the whole feed
    held = {
        cid: (key, rev)
        for cid, key, rev in zip(old.card_ids, old.cards, old.card_revs, strict=True)
    }
    # A card goes when its content or its version differs (A -> B -> A: back with a new version).
    changed = [c for c in new.cards if held.get(c.id) != (_card_key(c), c.rev)]
    old_events = list(old.events)
    new_events = [_event_key(e) for e in new.events]
    events: list[CodeFeedEntry] = list(new.events)
    total: int | None = None
    # The usual change: new lines on top, the oldest falling off the end. Then only the new
    # lines go, with how many to keep; anything else sends the whole list.
    for fresh in range(len(new_events) + 1):
        kept = new_events[fresh:]
        if kept == old_events[: len(kept)]:
            events, total = list(new.events[:fresh]), len(new_events)
            break
    return new.model_copy(
        update={
            "base": old.rev,
            "cards": changed,
            "card_ids": ids,
            "events": events,
            "events_total": total,
        }
    )


def make_delta(old: CodeFeed, new: CodeFeed) -> CodeFeed | None:
    """*new* as only what changed since *old* (both stamped); None when two cards are alike."""
    return _delta_from(_version_of(old), new)


class DeltaGap(ValueError):
    """A delta that does not start from the feed held."""


def apply_delta(held: CodeFeed, delta: CodeFeed) -> CodeFeed:
    """The whole feed after *delta*, from *held* (the feed at ``delta.base``). Raises DeltaGap."""
    if delta.base is None:
        return delta
    if held.rev != delta.base:
        raise DeltaGap(f"delta from {delta.base}, held {held.rev}")
    if not _unique([c.id for c in held.cards]):
        raise DeltaGap("the feed held names two cards alike")
    by_id = {c.id: c for c in held.cards}
    by_id.update({c.id: c for c in delta.cards})
    ids = delta.card_ids if delta.card_ids is not None else [c.id for c in held.cards]
    try:
        cards = [by_id[card_id] for card_id in ids]
    except KeyError as missing:
        raise DeltaGap(f"delta names card {missing} it does not carry") from None
    events = list(delta.events)
    if delta.events_total is not None:
        events = (events + list(held.events))[: delta.events_total]
    return delta.model_copy(
        update={
            "base": None,
            "card_ids": None,
            "events_total": None,
            "cards": cards,
            "events": events,
        }
    )


def fingerprint(folder: Path) -> Fingerprint:
    """Name, mtime and size of every file the feed reads. Blocking."""
    marks: list[tuple[str, int, int]] = []
    candidates = [folder / EVENTS_FILE]
    cards_dir = folder / CARDS_DIR
    try:
        candidates.extend(_card_paths(cards_dir))
    except (OSError, FeedError) as error:  # read_feed lists it; the mark changes when it's fixed
        marks.append((str(cards_dir), -1, getattr(error, "errno", None) or 0))
    for path in candidates:
        try:
            stat = path.stat()
        except OSError:
            continue
        marks.append((str(path), stat.st_mtime_ns, stat.st_size))
    try:
        is_dir = int(folder.is_dir())
    except OSError as error:
        is_dir = -(error.errno or 1)
    marks.append((str(folder), is_dir, 0))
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
        # What the cached feed was read from. snapshot() (get_code_feed) and
        # run() both refresh it.
        self._mark: tuple[Path, Fingerprint] | None = None
        self._feed: CodeFeed | None = None
        # What run() last pushed (or primed with): its own mark, so a
        # get_code_feed between a change and the next tick can't hide that
        # change from the push (TD-5440 review 1).
        self._pushed: tuple[Path, Fingerprint] | None = None
        # The cached feed's scrubbed frames, one for a window (with the folder's path)
        # and one for a phone or another computer (without it), made off the event loop
        # once per change and shared by the push and get_code_feed. Emptied whenever the
        # fingerprint says the folder changed (_refresh), and whenever a secret is
        # registered at run time (register_secret_value): a frame scrubbed before
        # that would still hold it, and the push sends frames as they are (TD-5444).
        # A get_code_feed reply still goes through the reply funnel's own scrub.
        # Keyed by (peer, base): base None is the whole feed, else a delta from that
        # version (TD-5442).
        self._frames: dict[tuple[bool, str | None], str] = {}
        self._frames_secrets = known_secrets_count()
        # TD-5442: each read gets a version; a push goes out only when it changes, as a
        # delta from the version last pushed to clients that apply deltas.
        self._versions = FeedVersions()
        self._pushed_rev: str | None = None
        #: During *on_change*: the version pushed before this one, which clients that
        #: apply deltas hold (TD-5442).
        self.push_base: str | None = None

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
        feed = self._versions.stamp(await asyncio.to_thread(read_feed, folder))
        self._mark = mark
        if feed is self._feed:
            return False  # the files were touched, the feed reads the same (TD-5442): same version
        self._feed = feed
        self._frames = {}
        return True

    async def wire(self, feed: CodeFeed, *, peer: bool) -> str:
        """*feed* as one scrubbed frame: for a window, or (*peer*) for a phone or another
        computer, which get no folder path. The cached feed's frames are made once per
        change; any other feed is scrubbed as it comes (TD-5444)."""
        return await self._frame(feed, peer, None, feed)

    async def wire_delta(self, base: str | None, *, peer: bool) -> str | None:
        """The current feed as a delta from version *base*, scrubbed, or None when *base* is
        not a recent version (send the whole feed then). Made once per change (TD-5442)."""
        current = self._feed
        if current is None or not base:
            return None
        delta = self._versions.delta(base)
        if delta is None or self._feed is not current:
            return None
        return await self._frame(current, peer, base, delta)

    async def reply(self, since: str | None, *, peer: bool) -> str:
        """``get_code_feed``'s answer: a delta from *since* when that version is known, else
        the whole current feed (TD-5442)."""
        feed = await self.snapshot()
        return await self.wire_delta(since, peer=peer) or await self.wire(feed, peer=peer)

    async def _frame(self, feed: CodeFeed, peer: bool, base: str | None, body: CodeFeed) -> str:
        secrets_now = known_secrets_count()
        if secrets_now != self._frames_secrets:
            self._frames = {}
            self._frames_secrets = secrets_now
        cached = feed is self._feed
        key = (peer, base)
        if cached and key in self._frames:
            return self._frames[key]
        frame = await asyncio.to_thread(wire_frame, for_peer(body) if peer else body)
        # Kept only if the feed is still the current one and no secret was registered
        # while it was being scrubbed.
        if cached and feed is self._feed and known_secrets_count() == self._frames_secrets:
            self._frames[key] = frame
        return frame

    async def run(self, stop: asyncio.Event) -> None:
        """Poll until *stop* is set. A failed tick is logged and retried.

        The first read only primes the cache: nobody has seen a feed yet,
        so there is no change to push.
        """
        primed = False
        while not stop.is_set():
            try:
                await self._refresh()
                # Take the mark and feed being pushed BEFORE the await: a change
                # plus a get_code_feed during a slow push moves self._mark, and
                # the next tick must still see that it differs from what was
                # pushed (TD-5440 review 2, item 1).
                mark, feed = self._mark, self._feed
                if feed is not None and feed.rev != self._pushed_rev:
                    before, self._pushed, self._pushed_rev = self._pushed_rev, mark, feed.rev
                    if primed:
                        try:
                            # *before* is the version clients that apply deltas hold (TD-5442).
                            self.push_base = before
                            await self._on_change(feed)
                        except BaseException:
                            self._pushed_rev = before  # not pushed: try again next tick
                            raise
                primed = True
            except Exception:
                log.exception("code feed: could not read or push the folder")
            await asyncio.sleep(self._interval)
