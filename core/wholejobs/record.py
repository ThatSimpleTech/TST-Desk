"""What is kept of a job: one folder, readable by hand and by ``compare``.

::

    job.json                 how it ended, the numbers, the engine's command
    model/001-request.json   the bytes the engine sent to the model
    model/calls.jsonl        when, which headers, which answer it got and how that went
    windows/1.jsonl          every message of that window, both ways, as it was
    before/ after/           the project folder and the data folder
    keys.json, opened.txt    what was put in the key store, what was opened
    engine/                  its own output, one file for each start
"""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, BinaryIO, TextIO

from .request import Request


class Recording:
    """Writes the folder of one job while it runs."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._began = time.monotonic()
        self._requests = 0
        self._files: list[TextIO] = []
        for name in ("model", "windows", "engine"):
            (folder / name).mkdir(parents=True, exist_ok=True)
        self._calls = self._open("model/calls.jsonl")

    def _open(self, name: str) -> TextIO:
        file = open(self.folder / name, "a", buffering=1, encoding="utf-8")  # noqa: SIM115
        self._files.append(file)
        return file

    def close(self) -> None:
        """Nothing more is recorded."""
        for file in self._files:
            file.close()

    def at(self) -> float:
        """Seconds since the job began."""
        return round(time.monotonic() - self._began, 4)

    # -- the model ------------------------------------------------------

    def next_request(self) -> int:
        """The number of the next request; one count for all model servers of the job."""
        self._requests += 1
        return self._requests

    def asked_list(self, path: str, headers: Mapping[str, str], known: bool) -> None:
        """The engine asked for something other than an answer."""
        row = {"at": self.at(), "get": path, "headers": dict(headers), "known": known}
        self._calls.write(json.dumps(row) + "\n")

    def asked(self, request: Request) -> dict[str, Any]:
        """Keep the request; the note its answer is told in."""
        (self.folder / f"model/{request.number:03d}-request.json").write_bytes(request.raw)
        return {
            "at": self.at(),
            "request": request.number,
            "path": request.path,
            "headers": dict(request.headers),
            "bytes": len(request.raw),
        }

    def answered(self, _request: Request, note: Mapping[str, Any]) -> None:
        """The answer is over, one way or the other."""
        self._calls.write(json.dumps({**note, "over": self.at()}, ensure_ascii=False) + "\n")

    # -- the windows ----------------------------------------------------

    def window(self, number: int) -> WindowLog:
        """The file of one window."""
        return WindowLog(self, self._open(f"windows/{number}.jsonl"))

    # -- the engine -----------------------------------------------------

    def engine_output(self, number: int) -> BinaryIO:
        """Where the engine's own output of this start goes."""
        return open(self.folder / f"engine/stderr-{number}.txt", "wb")

    # -- the folders ----------------------------------------------------

    def folders(self, when: str, folders: Mapping[str, Path]) -> None:
        """Copy the project and the data folder as they are now."""
        for name, source in folders.items():
            target = self.folder / when / name
            if source.is_dir():
                shutil.copytree(source, target, symlinks=True, ignore=_specials)

    def finish(self, facts: Mapping[str, Any]) -> None:
        """How the job ended; the last thing that is recorded."""
        self.close()
        text = json.dumps(facts, indent=1, ensure_ascii=False)
        (self.folder / "job.json").write_text(text + "\n", encoding="utf-8")


class WindowLog:
    """One window's messages, each on a line of its own, the message as it was sent."""

    def __init__(self, recording: Recording, file: TextIO) -> None:
        self._recording = recording
        self._file = file

    def note(self, who: str, frame: str, asks_for: str = "") -> None:
        """A message from ``window`` or ``engine``; or what happened to the ``connection``.

        With a question of the window's, the kind of message that answers it.
        """
        told = frame if _one_object(frame) else json.dumps(frame, ensure_ascii=False)
        more = f', "asks_for": "{asks_for}"' if asks_for else ""
        at = self._recording.at()
        self._file.write(f'{{"at": {at}, "from": "{who}"{more}, "message": {told}}}\n')


def _one_object(frame: str) -> bool:
    """Whether the frame can stand in a line as it is: a JSON object, as nearly all are."""
    if "\n" in frame or not frame.startswith("{"):
        return False
    try:
        json.loads(frame)
    except ValueError:
        return False
    return True


def _specials(folder: str, names: list[str]) -> set[str]:
    """Sockets and pipes hold no bytes to copy."""
    paths = {name: Path(folder) / name for name in names}
    return {n for n, p in paths.items() if not (p.is_symlink() or p.is_file() or p.is_dir())}
