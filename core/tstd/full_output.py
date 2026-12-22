"""A command's full output, kept in the chat's scratch folder (TD-5499).

A tool result holds a few thousand characters, so a long output reaches the
model with its middle left out. All of it goes to a file under
``session.scratch_path``, which ``fs_read`` and ``fs_grep`` open like any
workspace file, and the result names that file.

The text waits in memory until a block of it is full or somebody asks for the
file, so a short output never touches the disk. What is written went through
the same secret redaction as the events. The command runs while its output is
written and can put a link where a folder was, so no link is followed, and the
file is opened anew for each block and must still be the one made here.

Leaf module: only ``logging`` and ``scratch`` are imported from ``tstd``.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import re
import secrets
from pathlib import Path

from .logging import KeyStreams, get_logger, redact_secrets
from .scratch import SCRATCH_PARTS, ensure_scratch

log = get_logger("tstd.full_output")

#: Text that waits in memory before it is written.
_BLOCK_CHARS = 64 * 1024
#: Blocks end where a line does, so a secret is never split between two. Text
#: with no line end at all is cut here instead of being held for ever.
_LONGEST_LINE_CHARS = 1024 * 1024
#: How much of a line that is cut waits for what comes next: more than any
#: secret but a private key, which ``KeyStreams`` holds together itself.
_HELD_CHARS = 4096
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
#: Open each folder from the one before it. Windows has no ``dir_fd``.
_WALK = bool(_NOFOLLOW) and hasattr(os, "O_DIRECTORY") and os.open in os.supports_dir_fd
#: The end of a name :class:`FullOutput` gives a file.
_MADE_NAME = re.compile(r"((?:shell-stdout|shell-stderr|job-\d+)-)[0-9a-f]{8}(?=\.txt\b)")


def without_names(text: str) -> str:
    """*text* with the random part of any file name made here left out.

    The same command with the same output saves to a new file each time, and
    what compares two results must not take that for a difference.
    """
    return _MADE_NAME.sub(r"\1", text)


def _cut_in_line(text: str) -> int:
    """Where to cut *text*, a line with no end yet, so that no secret is split.

    A cut is safe when both sides are scrubbed to what the whole is. One that
    is not moves back past the secret. When there is none, *text* is one long
    secret from its start and all of it is scrubbed as one.
    """
    whole = redact_secrets(text)
    held = _HELD_CHARS
    while held < len(text):
        cut = len(text) - held
        if redact_secrets(text[:cut]) + redact_secrets(text[cut:]) == whole:
            return cut
        held *= 2
    return len(text)


class FullOutput:
    """Everything one stream (or one background job) printed."""

    def __init__(self, folder: Path, label: str) -> None:
        self.path = folder / f"{label}-{secrets.token_hex(4)}.txt"
        self._waiting: list[str] = []
        self._waiting_chars = 0
        self._keys = KeyStreams()
        self.size = 0  # bytes in the file
        self._file: tuple[int, int] | None = None  # device and inode, once made
        self._named = False
        self._problem: str | None = None
        self._turn = asyncio.Lock()

    async def add(self, text: str) -> None:
        """Take what was printed next."""
        if self._problem is not None:
            return
        self._waiting.append(text)
        self._waiting_chars += len(text)
        # Once the model knows the file, it may read it at any time.
        if self._named or self._waiting_chars >= _BLOCK_CHARS:
            await self._write(ended=False)

    async def save(self, *, ended: bool) -> str | None:
        """Put all of it in the file. Returns why that failed, or None.

        While the command still runs (*ended* False), the start of a line
        waits for the rest of it, or its last few thousand characters do when
        it is a long one. The file is there either way: the model is told its
        name now.
        """
        self._named = True
        await self._write(ended=ended)
        return self._problem

    async def finish(self) -> None:
        """The command ended: complete the file, if there is one."""
        if self._file is not None:
            await self._write(ended=True)

    async def _write(self, *, ended: bool) -> None:
        # Stopping a command cancels its readers. What they had read still
        # goes in, before what comes after it.
        await asyncio.shield(self._write_next(ended))

    async def _write_next(self, ended: bool) -> None:
        async with self._turn:
            text = "".join(self._waiting)
            end = len(text)
            if not ended:
                end = max(text.rfind("\n"), text.rfind("\r")) + 1
                longest = 2 * _HELD_CHARS if self._named else _LONGEST_LINE_CHARS
                if not end and len(text) >= longest:
                    end = await asyncio.to_thread(_cut_in_line, text)
            rest = text[end:]
            self._waiting = [rest] if rest and self._problem is None else []
            self._waiting_chars = len(rest)
            unmade = self._named and self._file is None
            if self._problem is not None or not (end or ended or unmade):
                return
            try:
                await asyncio.to_thread(self._append, text[:end], ended)
            except OSError as e:
                self._problem = e.strerror or type(e).__name__
                log.warning(
                    "full command output not saved",
                    extra={"extra_fields": {"file": self.path.name, "error": self._problem}},
                )

    def _append(self, text: str, ended: bool) -> None:
        clean = self._keys.scrub(self, text) + (self._keys.flush(self) if ended else "")
        # A NUL would make the file tools refuse the file as binary.
        data = clean.replace("\0", "\N{SYMBOL FOR NULL}").encode("utf-8", errors="replace")
        with os.fdopen(self._open(), "ab") as handle:
            handle.write(data)
        self.size += len(data)

    def _open(self) -> int:
        folder = self.path.parent
        flags = os.O_WRONLY | os.O_APPEND | _NOFOLLOW | getattr(os, "O_BINARY", 0)
        if self._file is None:
            flags |= os.O_CREAT | os.O_EXCL
        if _WALK:
            fd = self._open_walked(folder, flags)
        elif folder.resolve() != folder:
            raise OSError(errno.ELOOP, "a folder on its path is a link")
        else:
            ensure_scratch(folder)
            fd = os.open(self.path, flags, 0o600)
        info = os.fstat(fd)
        if self._file is None:
            self._file = (info.st_dev, info.st_ino)
        elif self._file != (info.st_dev, info.st_ino):
            os.close(fd)
            raise OSError(errno.ESTALE, "the file was replaced while the command ran")
        return fd

    def _open_walked(self, folder: Path, flags: int) -> int:
        workspace = folder.parents[len(SCRATCH_PARTS)]
        into = os.O_RDONLY | os.O_DIRECTORY
        dir_fd = os.open(workspace, into)
        try:
            for part in (*SCRATCH_PARTS, folder.name):
                # The command may have cleaned it away (``git clean -fdx``).
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, dir_fd=dir_fd)
                child = os.open(part, into | _NOFOLLOW, dir_fd=dir_fd)
                os.close(dir_fd)
                dir_fd = child
            return os.open(self.path.name, flags, 0o600, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
