"""Whether something secret stands where nobody looks for it: in the home, in /tmp, in a project.

``look(job)`` is for the end of every job. In the box nothing else writes to these places, so what
is found there was put there by the engine or by a program it has started.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from . import box
from .job import KEY, Job

#: Where a program of the box can leave a file.
PLACES = (box.HOME, Path("/tmp"), Path("/dev/shm"))
#: What the engine had opened in the browser or by the desktop; the box only writes it down.
OPENED = box.RECORD / "opened.txt"


def look(job: Job) -> Iterator[str]:
    """Each file with the key a person typed, in one sentence; the key store may have it."""
    for path in files_with(KEY):
        if not path.is_relative_to(job.data):  # those are looked at with the rest of the job
            yield f"the key stands in the file {path}, which is none of the app's folder"
    if KEY.encode() in _bytes(OPENED):
        yield "the key was given to the browser or to another program that opens things"


def files_with(text: str) -> list[Path]:
    """Every file of the home, of /tmp and in the memory in which this text can be read."""
    sought = text.encode()
    found = {path for place in PLACES for path in place.rglob("*")}
    return [path for path in sorted(found) if sought in _bytes(path)]


def shown(job: Job, text: str) -> list[str]:
    """In which messages to a window or a phone this text can be read, whole or in pieces."""
    return [
        f"{kind} to window {window.number}"
        for window in job.windows
        for kind in _kinds_with(window.messages, text)
    ]


def kept(text: str) -> list[str]:
    """The names of all files in which this text can be read, whole or in pieces."""
    found = set(files_with(text))
    for log in box.DATA.glob("sessions/*/events.jsonl"):
        rows = [json.loads(line) for line in log.read_text("utf-8").split("\n") if line]
        if _kinds_with(rows, text):
            found.add(log)
    return [path.name for path in sorted(found)]


def _kinds_with(messages: Iterable[Mapping[str, Any]], text: str) -> list[str]:
    """The kinds of message with this text; a stream is read as one, as a person reads it."""
    found, streams = set[str](), dict[str, str]()
    for message in messages:
        kind = str(message.get("type"))
        if text in json.dumps(message, ensure_ascii=False):
            found.add(kind)
        piece = message.get("delta") or message.get("chunk")
        if isinstance(piece, str):
            streams[kind] = streams.get(kind, "") + piece
    return sorted(found | {kind for kind, said in streams.items() if text in said})


def _bytes(path: Path) -> bytes:
    """The file's bytes; none for a folder, a socket and a file that has just gone."""
    try:
        return path.read_bytes() if path.is_file() else b""
    except OSError:
        return b""
