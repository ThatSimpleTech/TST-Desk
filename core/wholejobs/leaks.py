"""Whether something secret stands where nobody looks for it: in the home, in /tmp, in a project.

``look(job)`` is for the end of every job. In the box nothing else writes to these places, so what
is found there was put there by the engine or by a program it has started.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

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


def _bytes(path: Path) -> bytes:
    """The file's bytes; none for a folder, a socket and a file that has just gone."""
    try:
        return path.read_bytes() if path.is_file() else b""
    except OSError:
        return b""
