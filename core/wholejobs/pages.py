"""A recording as ``compare`` reads it: pages of lines, every line in its fixed form."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import stat
import tempfile
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

from .steady import FILES_LEFT_OUT, MESSAGES_APART, MESSAGES_LEFT_OUT, Steady, steady, steady_text

Page = list[Steady]
_SQLITE = b"SQLite format 3\0"


def one_line(value: object) -> str:
    """A JSON value by its content: the order of its fields and its blanks do not count."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def pages(folder: Path, may_swap: Mapping[str, str]) -> dict[str, Page]:
    """Everything of the recording that is compared, by the name it is told under."""
    found = {"the end": _ending(folder)}
    found |= _requests(folder, by_answer="requests" in may_swap)
    for path in sorted((folder / "windows").glob("*.jsonl")):
        found |= _window(f"window {path.stem}", path, may_swap)
    for name in ("keys.json", "opened.txt"):
        if (folder / name).is_file():
            found[name] = _text((folder / name).read_text(encoding="utf-8"))
    names = _names(folder)
    for part in ("before/project", "before/data", "after/project", "after/data"):
        found |= _folder(folder / part, part, names, may_swap)
    return found


def _ending(folder: Path) -> Page:
    """How the job and the engine ended, without what a clock or a counter measured."""
    facts = json.loads((folder / "job.json").read_text(encoding="utf-8"))
    kept = {n: facts.get(n) for n in ("good", "why", "model_calls", "windows", "left_running")}
    kept["exits"] = [run.get("exit") for run in facts.get("engine_runs", [])]
    return [steady(one_line(kept))]


def _requests(folder: Path, *, by_answer: bool) -> dict[str, Page]:
    """Each request to the model letter for letter, and how it was sent."""
    found: dict[str, Page] = {}
    others: Page = []
    for line in _lines((folder / "model/calls.jsonl").read_text(encoding="utf-8")):
        call = json.loads(line)
        head = steady(one_line({"path": call.get("path"), "headers": call["headers"]}))
        if "request" not in call:
            others.append(steady(one_line({"get": call["get"], "headers": call["headers"]})))
            continue
        number = int(call["request"])
        name = f"request {number}" if not by_answer else f"the request for {call['answer']}"
        raw = (folder / f"model/{number:03d}-request.json").read_bytes()
        found[name] = [head, steady(raw.decode("utf-8", "backslashreplace"))]
    return {"other calls to the model's server": others, **dict(sorted(found.items()))}


def _window(name: str, path: Path, may_swap: Mapping[str, str]) -> dict[str, Page]:
    """A window's messages by their content, on a page for each direction.

    Those whose place is not compared stand on pages of their own.
    """
    found: dict[str, Page] = {}
    chats: Page = []
    asked = False
    for line in _lines(path.read_text(encoding="utf-8")):
        row = json.loads(line)
        who, message = str(row["from"]), row["message"]
        kind = message.get("type") if isinstance(message, dict) else None
        asked = asked or kind == "list_sessions"
        if asked and kind == "session_list":  # the answer; the others are pushed
            chats, asked = [steady(one_line(message))], False
        _add(found, f"{name}, from the {who}", message, may_swap)
    return {**found, f"{name}, the list of chats": chats}


def _add(found: dict[str, Page], page: str, message: Any, may_swap: Mapping[str, str]) -> None:
    """Put a message on its page: one for its kind alone when its place is not compared."""
    kind = message.get("type") if isinstance(message, dict) else None
    if kind in MESSAGES_LEFT_OUT:
        return
    if may_swap and isinstance(message, dict):
        # It counts the messages before it, so it moves with them.
        message = {name: value for name, value in message.items() if name != "seq"}
    page = f"{page}: {kind}" if kind in may_swap or kind in MESSAGES_APART else page
    found.setdefault(page, []).append(steady(one_line(message)))


# -- files ----------------------------------------------------------------------------


def _names(folder: Path) -> dict[str, int]:
    """Made-up ids, numbered as the windows saw them: chats have folders named by theirs."""
    found: dict[str, int] = {}
    for path in sorted((folder / "windows").glob("*.jsonl")):
        for value in steady(path.read_text(encoding="utf-8")).values:
            found.setdefault(value, len(found) + 1)
    return found


def _folder(
    root: Path, told: str, names: Mapping[str, int], may_swap: Mapping[str, str]
) -> dict[str, Page]:
    """The files of a folder by their bytes, and the list of them with their rights."""
    found: dict[str, Page] = {}
    listed: Page = []
    seen: set[str] = set()
    for path in sorted(root.rglob("*")):
        inside = str(path.relative_to(root))
        if root.name == "data" and inside.startswith(tuple(FILES_LEFT_OUT)):
            continue
        name = _named(inside, names)
        while name in seen:  # named by the time and nothing else: still a file of its own
            name += "+"
        seen.add(name)
        what = f" -> {path.readlink()}" if path.is_symlink() else "/" * path.is_dir()
        rights = stat.S_IMODE(path.lstat().st_mode)
        if not name.endswith(("-wal", "-shm")):  # read together with their database
            listed.append(steady(f"{name}{what} {rights:o}"))
            if path.is_file() and not path.is_symlink():
                found |= _file(f"{told}/{name}", path, may_swap)
    return {f"the files of {told}": sorted(listed, key=lambda s: s.text), **found}


def _named(inside: str, names: Mapping[str, int]) -> str:
    fixed = steady(inside)
    for value in fixed.values:
        inside = inside.replace(value, f"<{names.get(value, 'unknown')}>")
    # A damaged file that was put aside has the time in its name.
    return steady_text(inside)


def _file(name: str, path: Path, may_swap: Mapping[str, str]) -> dict[str, Page]:
    data = path.read_bytes()
    if data.startswith(_SQLITE):
        rows = _database(path, loose=bool(may_swap))
        return {f"{name}, {table}": page for table, page in rows.items()}
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return {name: [Steady(repr(data), ())]}
    if may_swap and path.suffix == ".jsonl":
        found: dict[str, Page] = {}
        for line in _lines(text):
            try:
                row = json.loads(line)
            except ValueError:  # cut off by a hard stop, or damaged by the job
                found.setdefault(name, []).append(steady(line))
            else:
                _add(found, name, row, may_swap)
        return found
    return {name: _text(text)}


def _text(text: str) -> Page:
    return [steady(line) for line in _lines(text)]


def _lines(text: str) -> list[str]:
    """Cut at each newline and nowhere else; ``splitlines`` also cuts at signs inside a message."""
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def _database(path: Path, *, loose: bool) -> dict[str, Page]:
    """An SQLite file by its tables: its bytes also hold what was deleted, and free room."""
    found: dict[str, Page] = {"how it is made": []}
    with tempfile.TemporaryDirectory() as folder:
        for part in path.parent.glob(f"{path.name}*"):
            shutil.copy(part, folder)
        with closing(sqlite3.connect(Path(folder) / path.name)) as base:
            base.row_factory = sqlite3.Row
            made = base.execute("select name, type, sql from sqlite_master order by name")
            for name, kind, sql in [tuple(row) for row in made]:
                found["how it is made"].append(steady(f"{kind} {name}: {sql}"))
                # The inner tables of a word index are its own affair.
                if kind == "table" and "_fts_" not in name:
                    rows = [dict(row) for row in base.execute(f'select * from "{name}"')]
                    found[f"table {name}"] = _rows(rows, loose=loose)
    return found


def _rows(rows: list[dict[str, Any]], *, loose: bool) -> Page:
    if not loose:
        return [steady(json.dumps(row, default=repr)) for row in rows]
    # The id counts the rows before it, so it moves with them.
    kept = [{name: value for name, value in row.items() if name != "id"} for row in rows]
    return sorted((steady(json.dumps(row, default=repr)) for row in kept), key=lambda s: s.text)
