"""Decisions ledger (TD-704) — ``.tst/autonomy/DECISIONS.md``.

Class A and B decisions append to the ledger in the spec §12.3 format,
human-readable markdown that parses back into structured entries.  The
append is atomic and safe under concurrent sessions (file lock + append
mode).  Every entry names a revertable commit; an action that cannot be
attributed to a commit is **not** Class A.
"""

from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from ..held_folder import open_own
from ..logging import get_logger, redact_secrets
from ..own_files import leave_out_of_commits

# Advisory locks: flock on POSIX, an MSVCRT byte-range lock on Windows.
# (Platform-guarded imports so mypy never sees the other OS's module.)
if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

log = get_logger("tstd.autonomy.ledger")

DecisionClassT = Literal["A", "B", "C"]

# Workspace-relative ledger location (spec §12.3).
_LEDGER_REL = Path(".tst") / "autonomy" / "DECISIONS.md"


@dataclass(frozen=True)
class LedgerEntry:
    """One decision appended to the ledger (spec §12.3).

    Attributes:
        decision_class: ``"A"`` or ``"B"`` (C violations are refusals,
            not decisions the agent records for itself).
        what: What was chosen.
        why: Why it was chosen.
        commit: The revertable commit SHA the action is attributed to.
            Class A requires one (AC 3).
        timestamp: ISO-8601 UTC timestamp.
    """

    decision_class: DecisionClassT
    what: str
    why: str
    commit: str | None = None
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def undo_command(self) -> str | None:
        """The ``git revert`` command, when a commit is named."""
        return f"git revert {self.commit}" if self.commit else None


# ── Markdown format (spec §12.3) ───────────────────────────────────────


def format_entry(entry: LedgerEntry) -> str:
    """Render *entry* as a §12.3 markdown block.

    The ledger lives in the workspace, where somebody may read or commit
    it, so every field is redacted here too (SECUX-01).
    """
    ts = entry.timestamp.strftime("%Y-%m-%dT%H:%M:%SZ")
    commit_part = f" · commit {entry.commit}" if entry.commit else ""
    lines = [
        f"## {ts} · Class {entry.decision_class}{commit_part}",
        f"**Chose:** {redact_secrets(entry.what)}",
        f"**Why:** {redact_secrets(entry.why)}",
    ]
    if entry.undo_command:
        lines.append(f"**Undo:** `{entry.undo_command}`")
    return "\n".join(lines)


def parse_ledger(text: str) -> list[LedgerEntry]:
    """Parse ledger markdown back into structured entries.

    Round-trips ``format_entry`` output and tolerates the spec §12.3
    example exactly. A block nobody can read is left out (:func:`read_blocks`).
    """
    return read_blocks(text)[0]


def read_blocks(text: str) -> tuple[list[LedgerEntry], int]:
    """The entries of *text*, and how many blocks could not be read (EN-26).

    The file is in the workspace, so a person or a tool can write in it. One
    odd block hid every decision of the run from the check.
    """
    entries: list[LedgerEntry] = []
    unread = 0
    current: dict[str, str] = {}

    def keep(block: dict[str, str]) -> None:
        nonlocal unread
        try:
            entries.append(_entry_from_block(block))
        except ValueError as e:
            unread += 1
            log.warning("ledger block not read", extra={"extra_fields": {"error": str(e)}})

    for line in text.splitlines():
        if line.startswith("## "):
            if current:
                keep(current)
            current = {"_header": line[3:].strip()}
        elif current and line.startswith("**Chose:** "):
            current["what"] = line[len("**Chose:** ") :]
        elif current and line.startswith("**Why:** "):
            current["why"] = line[len("**Why:** ") :]
        elif current and line.startswith("**Undo:** `"):
            current["undo"] = line[len("**Undo:** `") : -1]
    if current:
        keep(current)
    return entries, unread


def _entry_from_block(block: dict[str, str]) -> LedgerEntry:
    header = block["_header"]
    ts_text, _, rest = header.partition(" · ")
    timestamp = datetime.strptime(ts_text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    cls_text, _, commit_text = rest.partition(" · ")
    decision_class = cls_text.removeprefix("Class ").strip()
    if decision_class not in {"A", "B", "C"}:
        raise ValueError(f"unknown decision class in ledger: {decision_class!r}")
    commit = None
    if commit_text.startswith("commit "):
        commit = commit_text[len("commit ") :].strip()
    return LedgerEntry(
        timestamp=timestamp,
        decision_class=decision_class,  # type: ignore[arg-type]
        what=block.get("what", ""),
        why=block.get("why", ""),
        commit=commit,
    )


# ── The ledger ─────────────────────────────────────────────────────────


class DecisionLedger:
    """Append-only decisions ledger for one workspace.

    Usage::

        ledger = DecisionLedger(workspace)
        await ledger.append(
            LedgerEntry(decision_class="A", what="...", why="...", commit="abc123")
        )
        entries = ledger.read()

    ``append`` is atomic and serialized across sessions (advisory file
    lock: ``flock`` on POSIX, an MSVCRT byte-range lock on Windows), so
    concurrent sessions never interleave or overwrite partial entries.
    """

    def __init__(self, workspace: str | Path) -> None:
        self.workspace = Path(workspace)
        self.path = self.workspace / _LEDGER_REL

    async def append(self, entry: LedgerEntry) -> None:
        """Append *entry* to the ledger (validated, atomic, locked).

        Raises:
            ValueError: If a Class A entry has no commit — an action
                that cannot be attributed to a commit is not Class A.
        """
        if entry.decision_class == "A" and entry.commit is None:
            raise ValueError("Class A decisions require a revertable commit")
        rendered = format_entry(entry) + "\n\n"
        await asyncio.to_thread(self._locked_append, rendered)

    def read(self) -> list[LedgerEntry]:
        """Return all entries in the ledger file (empty when absent)."""
        return self.read_counted()[0]

    def read_counted(self) -> tuple[list[LedgerEntry], int]:
        """:meth:`read`, and how many blocks of the file could not be read."""
        if not self.path.exists():
            return [], 0
        return read_blocks(self.path.read_text(encoding="utf-8", errors="replace"))

    def _locked_append(self, rendered: str) -> None:
        """Append *rendered* under an advisory lock (flock / MSVCRT)."""
        # The text holds words of a command, so it must not end up in a file outside.
        opened = open_own(self.path, self.workspace, os.O_WRONLY | os.O_APPEND)
        with open(opened, "a", encoding="utf-8") as f:
            leave_out_of_commits(self.workspace)
            fd = f.fileno()
            if sys.platform == "win32":
                # Windows append mode seeks to EOF before every write but
                # does not make seek+write atomic, so concurrent writers
                # can overwrite each other.  Locking byte 0 — a fixed
                # region every writer agrees on, never touched by payload
                # since appends land at EOF — gives flock's mutual
                # exclusion; the lock conflicts across handles within a
                # process as well as across processes, and LK_LOCK retries
                # for ~10s before raising.
                f.seek(0)
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                try:
                    f.write(rendered)
                    f.flush()  # payload must hit the OS before the lock drops
                finally:
                    f.seek(0)  # unlock the same region that was locked
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    f.write(rendered)
                finally:
                    fcntl.flock(fd, fcntl.LOCK_UN)
