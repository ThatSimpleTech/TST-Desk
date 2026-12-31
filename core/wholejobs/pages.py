"""A recording as ``compare`` reads it: pages of lines, every line in its fixed form."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import stat
import tempfile
from collections.abc import Iterable, Mapping
from contextlib import closing
from fnmatch import fnmatch
from itertools import zip_longest
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from .checks import JobFailed
from .picture import read
from .steady import (
    FILES_BY_THEIR_LETTERS,
    FILES_LEFT_OUT,
    MESSAGES_APART,
    MESSAGES_JOINED,
    MESSAGES_LEFT_OUT,
    MESSAGES_PUSHED,
    PAST_JOINED,
    ROWS_LEFT_OUT,
    TIMES_AHEAD,
    Steady,
    moment,
    steady,
)
from .taken import Row, Taken, goes_on

Page = list[Steady]
_SQLITE = b"SQLite format 3\0"
#: The fields in which the messages of a chat are counted.
_COUNTS = ("seq", "from_seq", "earliest_seq", "indexed_seq", "event_count")


def one_line(value: object) -> str:
    """A JSON value by its content: the order of its fields and its blanks do not count."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def pages(taken: Taken, may_swap: Mapping[str, str]) -> dict[str, Page]:
    """Everything of the recording that is compared, by the name it is told under."""
    return _Reader(taken, may_swap).pages()


class _Reader:
    """Puts one recording into its pages."""

    def __init__(self, taken: Taken, may_swap: Mapping[str, str]) -> None:
        self._taken = taken
        self._folder = taken.folder
        self._may_swap = may_swap
        self._names = self._numbered()

    def pages(self) -> dict[str, Page]:
        found = {"the end": self._ending()}
        found |= self._requests(by_answer="requests" in self._may_swap)
        for number, rows in self._taken.windows.items():
            found |= self._window(f"window {number}", rows)
        for name in ("keys.json", "opened.txt"):
            if (self._folder / name).is_file():
                found[name] = self._text((self._folder / name).read_text(encoding="utf-8"))
        for part in ("before/project", "before/data", "after/project", "after/data"):
            found |= self._files(self._folder / part, part)
        return found

    def _steady(self, text: str) -> Steady:
        return steady(text, self._taken.span)

    def _numbered(self) -> dict[str, int]:
        """Made-up ids, numbered as the windows saw them: chats have folders named by theirs."""
        found: dict[str, int] = {}
        for rows in self._taken.windows.values():
            for row in rows:
                for value in self._steady(one_line(_scanned(row.message))).values:
                    found.setdefault(value, len(found) + 1)
        return found

    def _ending(self) -> Page:
        """How the job and the engine ended, without what a clock or a counter measured."""
        facts = self._taken.facts
        kept = {n: facts.get(n) for n in ("good", "why", "model_calls", "windows", "left_running")}
        kept["exits"] = [run.get("exit") for run in facts.get("engine_runs", [])]
        return [self._steady(one_line(kept))]

    def _requests(self, *, by_answer: bool) -> dict[str, Page]:
        """Each request to the model letter for letter, and how it was sent."""
        found: dict[str, Page] = {}
        others: Page = []
        for call in self._taken.calls:
            head = self._steady(one_line({"path": call.get("path"), "headers": call["headers"]}))
            if "request" not in call:
                if not self._taken.by_the_clock(call):
                    told = one_line({"get": call["get"], "headers": call["headers"]})
                    others.append(self._steady(told))
                continue
            number = int(call["request"])
            name = f"request {number}" if not by_answer else f"the request for {call['answer']}"
            raw = (self._folder / f"model/{number:03d}-request.json").read_bytes()
            found[name] = [head, self._steady(raw.decode("utf-8", "backslashreplace"))]
        return {"other calls to the model's server": others, **dict(sorted(found.items()))}

    # -- messages ---------------------------------------------------------------------

    def _window(self, name: str, rows: list[Row]) -> dict[str, Page]:
        """A window's messages by their content, on a page for each direction.

        Those whose place is not compared stand on pages of their own.
        """
        found: dict[str, Page] = {}
        asked = {a for kind in MESSAGES_PUSHED for _, a in self._taken.answers(rows, kind)}
        kept = [r for n, r in enumerate(rows) if r.kind not in MESSAGES_PUSHED or n in asked]
        for who in dict.fromkeys(row.who for row in kept):
            of_one = [row for row in kept if row.who == who]
            told = [self._ahead(row) for row in of_one]
            past = [row.replayed for row in of_one]
            found |= self._messages(f"{name}, from the {who}", told, past)
        for kind in MESSAGES_PUSHED:
            found[f"{name}, the last {kind}"] = self._last(rows, kind)
        return {**found, f"{name}, the list of chats": self._list(rows)}

    def _ahead(self, row: Row) -> Any:
        """The message, with the times that lie ahead told by how far, and a picture by its text."""
        message = _scanned(self._taken.before_the_clock(row))
        return _by_how_far(message, span.began + row.at) if (span := self._taken.span) else message

    def _messages(
        self, name: str, messages: Iterable[Any], past: Iterable[bool] = ()
    ) -> dict[str, Page]:
        """Messages in their order; those that may swap on a page for each kind."""
        found: dict[str, list[Any]] = {}
        numbers: dict[str, list[int]] = {}
        for message in self._joined(messages, past):
            kind = message.get("type") if isinstance(message, dict) else None
            if kind in MESSAGES_LEFT_OUT:
                continue
            if isinstance(message, dict):
                message = self._counted(message)
                if self._may_swap and "seq" in message:
                    seq = message.pop("seq")  # it counts the messages before it: moves with them
                    if "ts" in message and "session_id" in message:
                        numbers.setdefault(message["session_id"], []).append(seq)
            apart = self._apart(message, kind)
            found.setdefault(f"{name}: {apart}" if apart else name, []).append(message)
        if numbers:
            found[f"{name}, their numbers"] = [
                {"session_id": chat, "seq": _runs(seqs)} for chat, seqs in numbers.items()
            ]
        return {page: [self._steady(one_line(m)) for m in lines] for page, lines in found.items()}

    def _apart(self, message: Any, kind: str | None) -> str | None:
        """What page of its own the message is on: its kind's, or that of one field's value."""
        if kind in self._may_swap or kind in MESSAGES_APART:
            return kind
        for field in (swapped.partition(".") for swapped in self._may_swap):
            if field[0] == kind and field[2]:
                return (
                    f"{kind} with {field[2]} {self._steady(one_line(message.get(field[2]))).text}"
                )
        return None

    def _joined(self, messages: Iterable[Any], past: Iterable[bool]) -> list[Any]:
        """The messages, with those that were cut by the clock in one piece again.

        And with a chat's past as one engine sends it, piece by piece, and another in one.
        """
        told: list[Any] = []
        last: dict[object, dict[str, Any]] = {}
        in_one: dict[object, bool] = {}  # whether the last one came as the past, or goes on so
        for message, replayed in zip_longest(messages, past, fillvalue=False):
            if not (isinstance(message, dict) and "ts" in message):
                told.append(message)
                continue
            chat, before = message.get("session_id"), last.get(message.get("session_id"))
            if before and goes_on(before, message):
                text = MESSAGES_JOINED[message["type"]][1]
                before[text] += message[text]
                continue
            if before and in_one[chat] and goes_on(before, message, PAST_JOINED):
                text = PAST_JOINED[message["type"]][1]
                before[text] += message[text]
                before["seq"] = message["seq"]
                continue
            in_one[chat] = replayed
            last[chat] = message = dict(message)
            told.append(message)
        return told

    def _counted(self, message: dict[str, Any]) -> dict[str, Any]:
        """The message with its counts as if nothing had been cut, and its time looked at."""
        chat = message.get("session_id")
        told = {n: self._taken.count(chat, v) if n in _COUNTS else v for n, v in message.items()}
        if kind_took := self._taken.too_long(message):
            told["duration"] = kind_took
        if isinstance(rows := message.get("sessions"), list):
            told["sessions"] = [self._counted(r) if isinstance(r, dict) else r for r in rows]
        return told

    def _list(self, rows: list[Row]) -> Page:
        """The answer to the last question for the list, and what the window knew before it."""
        before, last = self._taken.lists(rows)
        if last is None:
            return []
        # Whether a window that is there for a moment is sent one at all is a matter of chance.
        news = _news(before, last) if before else []
        told = {"what the last list before it did not say yet": news}
        return [self._steady(one_line(self._counted(last))), self._steady(one_line(told))]

    def _last(self, rows: list[Row], kind: str) -> Page:
        """What the answer to the last question for this kind says that the one before did not."""
        if not (asked := self._taken.answers(rows, kind)):
            return []
        question, answer = asked[-1]
        earlier = [row for row in rows[:question] if row.kind == kind]
        if not earlier:
            return []
        was, now = self._ahead(earlier[-1]), self._ahead(rows[answer])
        news = []
        for name in sorted({**was, **now}):
            before, after = (self._steady(one_line(each.get(name))) for each in (was, now))
            if before != after:  # a time that is another one of this run is no news
                news.append({"field": name, "was": was.get(name), "is": now.get(name)})
        return [self._steady(one_line({"what the last one before it did not say yet": news}))]

    # -- files ------------------------------------------------------------------------

    def _files(self, root: Path, told: str) -> dict[str, Page]:
        """The files of a folder, and the list of them with their rights."""
        found: dict[str, Page] = {}
        listed: Page = []
        seen: set[str] = set()
        for path in sorted(root.rglob("*")):
            inside = str(path.relative_to(root))
            if root.name == "data" and inside.startswith(tuple(FILES_LEFT_OUT)):
                continue
            whole = self._named(inside)
            name = re.sub(r"<time [^>]*>", "<time>", whole)
            while name in seen:  # named by the time and nothing else: still a file of its own
                name += "+"
            seen.add(name)
            what = f" -> {path.readlink()}" if path.is_symlink() else "/" * path.is_dir()
            rights = stat.S_IMODE(path.lstat().st_mode)
            if not name.endswith(("-wal", "-shm")):  # read together with their database
                listed.append(self._steady(f"{whole}{what} {rights:o}"))
                if path.is_file() and not path.is_symlink():
                    by_content = root.name == "data" and not any(
                        fnmatch(inside, shape) for shape in FILES_BY_THEIR_LETTERS
                    )
                    found |= self._file(f"{told}/{name}", path, by_content=by_content)
        return {f"the files of {told}": sorted(listed, key=lambda s: s.text), **found}

    def _named(self, inside: str) -> str:
        fixed = self._steady(inside)
        # The whole id before its first letters, by which a chat's copy of the project is named.
        for value in sorted(fixed.values, key=len, reverse=True):
            inside = inside.replace(value, f"<{self._names.get(value, 'unknown')}>")
        # A damaged file that was put aside has the time in its name.
        return self._steady(inside).text

    def _file(self, name: str, path: Path, *, by_content: bool) -> dict[str, Page]:
        data = path.read_bytes()
        if data.startswith(_SQLITE):
            return {f"{name}, {table}": page for table, page in self._database(path).items()}
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            # Its other bytes as \xff; the ids in it are paired as in every file.
            shown = data.decode("utf-8", "backslashreplace")
            return {name: [Steady("no text:", ()), *self._text(shown)]}
        # A copy that was put aside has more after it, as in ``list.json.bak``.
        if by_content and ".jsonl" in path.suffixes:
            return self._log(name, text)
        if by_content and ".json" in path.suffixes:
            try:
                return {name: [self._steady(one_line(json.loads(text)))]}
            except ValueError:  # damaged by the job
                pass
        return {name: self._text(text)}

    def _log(self, name: str, text: str) -> dict[str, Page]:
        """A file with a message on each line."""
        rows: list[Any] = []
        broken: Page = []
        for line in _lines(text):
            try:
                rows.append(json.loads(line))
            except ValueError:  # cut off by a hard stop, or damaged by the job
                broken.append(self._steady(f"before line {len(rows) + 1}: {line}"))
        found = self._messages(name, rows)
        return {**found, f"{name}, what is no JSON": broken} if broken else found

    def _text(self, text: str) -> Page:
        return [self._steady(line) for line in _lines(text)]

    def _database(self, path: Path) -> dict[str, Page]:
        """An SQLite file by its tables: its bytes also hold what was deleted, and free room."""
        found: dict[str, Page] = {"how it is made": []}
        with tempfile.TemporaryDirectory() as folder:
            for part in path.parent.glob(f"{path.name}*"):
                shutil.copy(part, folder)
            with closing(sqlite3.connect(Path(folder) / path.name)) as base:
                base.row_factory = sqlite3.Row
                made = base.execute("select name, type, sql from sqlite_master order by name")
                for name, kind, sql in [tuple(row) for row in made]:
                    found["how it is made"].append(self._steady(f"{kind} {name}: {sql}"))
                    # The inner tables of a word index are their own affair.
                    if kind == "table" and "_fts_" not in name:
                        rows = [dict(row) for row in base.execute(f'select * from "{name}"')]
                        found[f"table {name}"] = self._rows([self._counted(row) for row in rows])
        return found

    def _rows(self, rows: list[dict[str, Any]]) -> Page:
        if not self._may_swap:
            return [self._steady(json.dumps(row, default=repr)) for row in rows]
        # The id counts the rows before it, so it moves with them; they are still in the order
        # of their time.
        kept = [{name: value for name, value in row.items() if name != "id"} for row in rows]
        told = [self._steady(json.dumps(row, default=repr)) for row in kept]
        order: Page = []
        if rows and "id" in rows[0]:
            times = [row["ts"] for row in rows if "ts" in row]
            order = [self._steady(f"rows {_runs([row['id'] for row in rows])}")]
            order += [Steady("not in the order of their time", ())] * (times != sorted(times))
        return [*sorted(told, key=lambda s: s.text), *order]


def _scanned(message: Any) -> Any:
    """The message, with what stands in the picture for a phone's camera in the picture's place.

    How it is drawn is the engine's own affair, and the code and the port in it are paired like
    those beside it. One that cannot be read stays: ``steady.py`` has its form.
    """
    if not (isinstance(message, dict) and isinstance(svg := message.get("qr_svg"), str)):
        return message
    try:
        said = read(svg)
    except (JobFailed, ElementTree.ParseError, ValueError, IndexError):
        return message
    return {**{n: v for n, v in message.items() if n != "qr_svg"}, "what qr_svg says": said}


def _by_how_far(value: Any, now: float) -> Any:
    """The value, and in it the times that lie ahead told by how far from *now*."""
    if isinstance(value, list):
        return [_by_how_far(each, now) for each in value]
    if not isinstance(value, dict):
        return value
    told = {}
    for name, each in value.items():
        if name in TIMES_AHEAD and isinstance(each, str) and (then := moment(each)):
            each = f"{steady(each).text}, {round(then[0] - now, -1):.0f} s ahead"
        told[name] = _by_how_far(each, now)
    return told


def _news(before: dict[str, Any], now: dict[str, Any]) -> list[dict[str, Any]]:
    """What a list of chats says that the one before it did not.

    But not that a chat is no longer at work: ``unasked.still_at_work`` tells that.
    """
    old, new = ({row["session_id"]: row for row in m["sessions"]} for m in (before, now))
    told: list[dict[str, Any]] = []
    for chat in sorted({**old, **new}, key=lambda c: str((new.get(c) or old[c]).get("created_at"))):
        if chat not in old or chat not in new:
            told.append({"session_id": chat, "was" if chat in old else "is": "there"})
            continue
        for name in [n for n in new[chat] if n not in ROWS_LEFT_OUT]:
            was = old[chat].get(name)
            if was != new[chat][name] and (name, was) != ("busy", True):
                told.append({"session_id": chat, "field": name, "was": was, "is": new[chat][name]})
    return told


def _runs(numbers: list[int]) -> str:
    """The numbers, in short where they go up one by one."""
    parts: list[list[int]] = []
    for number in numbers:
        if parts and number == parts[-1][-1] + 1:
            parts[-1][1:] = [number]
        else:
            parts.append([number])
    return ", ".join("-".join(map(str, part)) for part in parts)


def _lines(text: str) -> list[str]:
    """Cut at each newline and nowhere else; ``splitlines`` also cuts at signs inside a message."""
    return re.findall(r"[^\n]*\n|[^\n]+", text)
