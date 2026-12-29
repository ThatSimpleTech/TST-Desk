"""What a job is, and what it has in its hands while it runs."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import inspect
import json
import pkgutil
import subprocess
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import box
from .checks import JobFailed
from .engine import Engine
from .model import StandIn
from .record import Recording
from .window import Way, Window

#: The key the person types for the stand-in server. It opens nothing.
KEY = "sk-stand-in-7Qm2Xv9LrT4bWc8NzK1pYd6H"

#: For ``may_swap`` in a job that uses a chat after ``start_again``.
WOKEN = {
    "cost_update": "A chat that is woken after a start tells what it has cost so far, while the "
    "engine tells its settings or goes on with the turn that was cut off. Either can come first."
}

Run = Callable[["Job"], Awaitable[None]]


@dataclass(frozen=True)
class Kind:
    """One job as it is written down: its name, what it protects, its code."""

    name: str
    protects: str
    run: Run
    #: The file of ``jobs/`` it stands in.
    subject: str
    #: Kinds of message whose place among the others really changes from run to
    #: run, each with its reason; ``requests`` stands for the calls to the model.
    may_swap: Mapping[str, str] = field(default_factory=dict)
    #: A fault today's engine is known to have: what the job says when it meets the
    #: fault, and what the fault is, with its proof.
    known_fault: Mapping[str, str] = field(default_factory=dict)
    #: The clock decides whether that fault shows: a run without it says nothing of it.
    by_chance: bool = False
    #: Seconds after which the job is given up.
    limit: float = 180.0
    #: It takes long, so it is begun before the others and nobody waits for it at the end.
    long: bool = False

    def fault(self, why: str) -> str:
        """The known fault that *why* tells of, or nothing."""
        return next((fault for says, fault in self.known_fault.items() if says in why), "")


_KINDS: dict[str, Kind] = {}


def job(
    protects: str,
    *,
    may_swap: Mapping[str, str] | None = None,
    known_fault: Mapping[str, str] | None = None,
    by_chance: bool = False,
    limit: float = 180.0,
    long: bool = False,
) -> Callable[[Run], Run]:
    """Make a job of this function; *protects* says in one sentence what it keeps."""

    def register(run: Run) -> Run:
        name = str(run.__name__).replace("_", "-")
        subject = Path(inspect.getfile(run)).stem
        if name in _KINDS:
            raise ValueError(f"two jobs are called {name}: {_KINDS[name].subject} and {subject}")
        _KINDS[name] = Kind(
            name,
            protects,
            run,
            subject,
            dict(may_swap or {}),
            dict(known_fault or {}),
            by_chance,
            limit,
            long,
        )
        return run

    return register


def every() -> dict[str, Kind]:
    """All jobs by name, from every file of ``jobs/``."""
    from . import jobs

    for found in sorted(m.name for m in pkgutil.iter_modules(jobs.__path__)):
        importlib.import_module(f"{jobs.__name__}.{found}")
    return dict(sorted(_KINDS.items(), key=lambda k: (k[1].subject, k[0])))


def _tells(path: Path, text: str) -> bool:
    """Whether a chat's file holds this text, as one thing or as pieces of an answer."""
    data = path.read_bytes()
    if text.encode() in data:
        return True
    if path.name != "events.jsonl":
        return False
    with contextlib.suppress(ValueError):  # a line is being written
        lines = [json.loads(line) for line in data.split(b"\n") if line]
        return text in "".join(line.get("delta") or "" for line in lines)
    return False


class Job:
    """One job while it runs: the engine, the model, the windows, the folders."""

    def __init__(self, recording: Recording, engine: Sequence[str], watch: bool) -> None:
        self.recording = recording
        self.windows: list[Window] = []
        self.work = box.WORK
        self.data = box.DATA
        self.home = box.HOME
        self._ids = 0
        self._trouble: list[str] = []
        self._told: list[str] = []
        self.engine = Engine(engine, recording, watch, self._quits, self._trouble.append)
        self._before = False
        self.model = StandIn(recording, self._trouble.append)
        #: ``model`` and those the job added with ``another_model``.
        self.models = [self.model]

    # -- before the engine is there ------------------------------------

    def put(self, name: str, text: str | bytes) -> Path:
        """Put a file in the project folder."""
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return path

    async def another_model(self) -> StandIn:
        """One more model server, with an address and answers of its own."""
        server = StandIn(self.recording, self._trouble.append, len(self.models) + 1)
        self.models.append(server)
        await server.start()
        return server

    async def start(self) -> None:
        """Start the engine; the folders are kept as they are just before the first start."""
        if not self._before:
            self._before = True
            self.recording.folders("before", {"project": self.work, "data": self.data})
        await self.engine.start()

    # -- windows ---------------------------------------------------------

    async def window(self) -> Window:
        """A new window of the app; the engine is started when it does not run yet."""
        if not self.engine.running:
            await self.start()
        window = await self.line()
        await window.greet()
        return window

    async def line(self, way: Way | None = None) -> Window:
        """A window that is connected and has said nothing yet, for a job about the hello."""
        window = Window(self, len(self.windows) + 1, way or Way())
        self.windows.append(window)
        await window.connect()
        return window

    async def phone(self, window: Window, name: str = "Phone") -> Window:
        """A phone that reads the code *window* shows, is paired with it and connects."""
        code = await window.ask("start_pairing", "pairing_code")
        phone = await self.line(Way(host=code["host"], port=code["port"]))
        await phone.send("pair", code=code["code"], device_name=name, version=1)
        phone.way.token = str((await phone.wait("pair_ok"))["token"])
        await phone.closed()
        await phone.connect()
        await phone.greet()
        return phone

    async def open_chat(self, key: str | None = KEY) -> Window:
        """A new computer up to an open chat: a window, the model, the project folder."""
        window = await self.window()
        await window.add_model(key)
        await window.open_project()
        await window.show(window.chat)
        return window

    # -- afterwards ------------------------------------------------------

    def read(self, name: str) -> str:
        """The text of a file of the project folder."""
        path = self.work / name
        if not path.is_file():
            raise JobFailed(f"there is no {name} in the project folder: {sorted(self.files())}")
        return path.read_text(encoding="utf-8")

    def program(self, name: str, text: str) -> None:
        """Give the person's computer a program: *text* is a script, whole, with its ``#!``."""
        path = self.home / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def git(self, *words: str) -> str:
        """What git says in the project's folder."""
        whole = ("git", "-c", "init.defaultBranch=main", *words)
        done = subprocess.run(whole, cwd=self.work, check=True, capture_output=True, text=True)
        return done.stdout

    def repository(self) -> None:
        """Make the project a git repository, with what is there as its first commit.

        Git's own files hold times, packed, so they lie outside the recorded folders.
        """
        self.git("init", "-q", f"--separate-git-dir={self.home / 'work.git'}")
        self.git("config", "user.name", "Person")
        self.git("config", "user.email", "person@example.com")
        self.git("add", ".")
        self.git("commit", "-qm", "first")

    def files(self) -> dict[str, bytes]:
        """The project's files as a person sees them: without hidden ones."""
        return {
            str(path.relative_to(self.work)): path.read_bytes()
            for path in sorted(self.work.rglob("*"))
            if path.is_file()
            and not any(p.startswith(".") for p in path.relative_to(self.work).parts)
        }

    def files_with(self, text: str) -> list[str]:
        """The names of the engine's files in which this text can be read."""
        paths = [path for path in sorted(self.data.rglob("*")) if path.is_file()]
        return [path.name for path in paths if text.encode() in path.read_bytes()]

    def _quits(self, quits: bool) -> None:
        for model in self.models:
            model.engine_quits(quits)

    async def saved(self, text: str = "", seconds: float = 60) -> None:
        """Until *text*, if any, stands in a chat's file and the engine has stopped writing.

        A text of the model's may stand there in any number of pieces.
        A window can have a text a moment before the disk, and the list of chats is written
        again a quarter of a second later. A kill in between would leave it to the clock what
        is there afterwards. That the engine writes no more only a clock can tell: one second.
        """
        async with asyncio.timeout(seconds):
            before, since = self._written(), time.monotonic()
            while time.monotonic() - since < 1 or not (
                not text or any(_tells(path, text) for path in before if "sessions" in path.parts)
            ):
                await asyncio.sleep(0.05)
                if (now := self._written()) != before:
                    before, since = now, time.monotonic()

    async def start_again(self, window: Window, *chats: str, parent: int | None = None) -> None:
        """Start the engine anew; *window* connects and shows no chat yet.

        The engine wakes a chat when it is first named, and writes in it then. A window that
        opens a chat in that moment gets it as the past or as news, as the clock has it. So the
        chat of the window (or *chats*) is woken by a small question first.
        """
        await self.engine.start(parent=parent)
        await window.connect()
        await window.greet()
        for chat in chats or filter(None, [window.chat]):
            await window.ask("get_hooks", "hooks_state", session_id=chat)
        await self.saved("")

    def _written(self) -> dict[Path, tuple[int, int]]:
        """The files of the data folder without the log: when each was written, and its size."""
        found = {}
        for path in box.below(self.data):
            with contextlib.suppress(FileNotFoundError):  # a temporary file, gone by now
                if path.is_file() and "logs" not in path.parts:
                    found[path] = (path.stat().st_mtime_ns, path.stat().st_size)
        return found

    def keys(self) -> dict[str, str]:
        """What is in the key store."""
        found: dict[str, str] = json.loads(box.KEYS.read_text()) if box.KEYS.exists() else {}
        return found

    # -- for the parts of a job ------------------------------------------

    def next_id(self) -> str:
        """The next id for a message; the same in every run."""
        self._ids += 1
        return f"00000000-0000-4000-8000-{self._ids:012d}"

    def trouble(self) -> None:
        """Raise what went wrong beside the windows, if anything did."""
        if self._trouble:
            raise JobFailed("; ".join(self._trouble))

    def tell(self, what: str) -> None:
        """Say this beside the job's result, good or not: a time that is told and not judged."""
        self._told.append(what)

    def note(self) -> dict[str, Any]:
        """The job's numbers for the recording."""
        return {
            "told": self._told,
            "model_calls": sum(len(model.requests) for model in self.models),
            "engine_runs": self.engine.runs,
            "windows": len(self.windows),
        }
