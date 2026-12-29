"""A project folder and its undo store, for the tests of TD-5585."""

from __future__ import annotations

import os
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

from tstd.undo_store import UndoStore
from tstd.undo_view import Change

Snapshot = dict[str, tuple[str, int, bytes]]


class Project:
    """``chat`` is the chat that the short methods speak for."""

    def __init__(self, base: Path, name: str = "project", chat: str = "A") -> None:
        self.data = base / "data"
        self.top = base / name
        self.top.mkdir(parents=True, exist_ok=True)
        self.chat = chat
        self._calls = 0

    @property
    def store(self) -> UndoStore:
        return UndoStore.for_project(self.data, self.top)

    def write(self, path: str, text: str | bytes) -> Path:
        full = self.top / path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(text.encode() if isinstance(text, str) else text)
        return full

    def text(self, path: str) -> str:
        return (self.top / path).read_text()

    def point(
        self, kind: str, call_id: str = "", chat: str = "", paths: list[str] | None = None
    ) -> int:
        self._calls += 1
        number = self.store.point(chat or self.chat, self._calls, kind, call_id, paths)
        assert number is not None, self.store.why_off()
        return number

    def turn(self, chat: str = "") -> int:
        return self.point("turn", chat=chat)

    def call(self, do: Callable[[], object], chat: str = "", paths: list[str] | None = None) -> int:
        """A call of the agent with a point on both sides; the point after it."""
        call_id = f"call-{self._calls}"
        self.point("before", call_id, chat, paths)
        do()
        return self.point("after", call_id, chat, paths)

    def shell(self, command: str, chat: str = "") -> int:
        return self.call(lambda: self.sh(command), chat)

    def sh(self, command: str) -> None:
        subprocess.run(["sh", "-c", command], cwd=self.top, check=True, capture_output=True)

    def changes(self, a: int, b: int) -> dict[str, tuple[str, str]]:
        return {c.path: (c.how, c.by) for c in self.changed(a, b)}

    def changed(self, a: int, b: int) -> list[Change]:
        return self.store.changed(a, b)

    def snapshot(self, git: bool = False) -> Snapshot:
        return snapshot_of(self.top, git)


def snapshot_of(top: Path, git: bool = False) -> Snapshot:
    """Everything in the folder *top*: kind, rights and content of each path."""
    found: Snapshot = {}
    for here, folders, names in os.walk(top):
        if not git and ".git" in folders:
            folders.remove(".git")
        for name in [*folders, *names]:
            full = os.path.join(here, name)
            st = os.lstat(full)
            rel = os.path.relpath(full, top)
            if stat.S_ISLNK(st.st_mode):
                found[rel] = ("link", 0, os.fsencode(os.readlink(full)))
            elif stat.S_ISDIR(st.st_mode):
                found[rel] = ("folder", stat.S_IMODE(st.st_mode), b"")
            elif stat.S_ISREG(st.st_mode):
                with open(full, "rb") as handle:
                    found[rel] = ("file", stat.S_IMODE(st.st_mode), handle.read())
    return found


def fill(p: Project) -> None:
    """Files of the usual kinds, one in a folder of its own, and an empty folder."""
    p.write("readme.md", "hello\n")
    p.write("src/main.py", "print('one')\n")
    p.write("src/deep/er/util.py", "x = 1\n")
    p.write("data.bin", bytes(range(256)) * 40)
    p.write(".env", "NAME=value\n")
    p.write("empty.txt", b"")
    (p.top / "hollow").mkdir()
