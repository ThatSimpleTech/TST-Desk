"""Content search and path globs for the read tools (TD-5102).

``fs_grep`` searches file contents with a regular expression so a search
never needs a shell call, which asks.  It is a read tool: Class A inside
the workspace wall, refused outside it by the dispatcher's path guard.

Which files it reads comes from :mod:`.search_files`.  The search runs in
this process, so it behaves the same on every machine whether or not
ripgrep is installed.

Matching uses the ``regex`` package, not ``re``: the stdlib engine has no
time limit and holds the GIL while it backtracks, so one model-written
pattern with nested repeats could spin for hours on an ordinary line and
freeze the whole daemon.  Here each line's match runs outside the GIL
with a time limit, the search as a whole has one, and the handler stops
it when the user stops the turn.
"""

from __future__ import annotations

import contextlib
import io
import os
import threading
import time
from collections import deque
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from pathlib import Path

from ..late import regex
from .results import HandlerRefusal
from .search_files import glob_matcher, iter_files
from .search_skips import BINARY, LARGE, OUTSIDE, UNREADABLE, LeftOut, NotSearched

#: Output modes, named for what each line is.
OUTPUT_MODES = ("files", "content", "count")

#: Default and hard caps on result lines (files, matching lines or counts).
DEFAULT_MAX_RESULTS = 200
MAX_RESULTS_CAP = 2000

#: Context lines before and after a match are capped so one call cannot
#: return a whole file as "context".
MAX_CONTEXT_LINES = 10

#: Files bigger than this are left out of a folder search: they are logs,
#: data or bundles.  The result names them, and one named as the path is
#: searched whatever its size (TD-5501).
MAX_FILE_BYTES = 2 * 1024 * 1024

#: Files scanned per call.  A search that reaches it says so.
MAX_FILES_SCANNED = 20_000

#: A matching line longer than this is cut, so minified files stay readable.
MAX_LINE_CHARS = 300

#: Longest one line may take to match.  A pattern that backtracks badly
#: on a line stops the search there, with what it found so far.
LINE_MATCH_SECONDS = 1.0

#: Longest one search may run before it stops with what it found.
MAX_SEARCH_SECONDS = 30.0

_BINARY_SNIFF_BYTES = 8192

#: About how much of a file is in memory at a time, rounded up to whole lines.
_READ_CHARS = 1 << 16


# ── grep ─────────────────────────────────────────────────────────────────


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _file_lines(path: Path, *, any_size: bool) -> Generator[str]:
    """The file's lines, read as they are needed, split and numbered as fs_read does.

    Raises :class:`NotSearched` for a binary or unreadable file, and for a
    large one unless *any_size*.
    """
    try:
        with (
            path.open("rb") as raw,
            io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="") as text,
        ):
            if not any_size and os.fstat(raw.fileno()).st_size > MAX_FILE_BYTES:
                raise NotSearched(LARGE)
            if b"\0" in raw.read(_BINARY_SNIFF_BYTES):
                raise NotSearched(BINARY)
            raw.seek(0)
            while whole_lines := text.readlines(_READ_CHARS):
                yield from "".join(whole_lines).splitlines()
    except OSError as e:
        raise NotSearched(UNREADABLE) from e


def _clip(line: str) -> str:
    if len(line) <= MAX_LINE_CHARS:
        return line
    return line[:MAX_LINE_CHARS] + " …"


#: Search stopped because the user stopped the turn.
STOPPED = "Search stopped: the user stopped the turn."


class _Halt(Exception):
    """The search must end; the message is the note the result carries."""


@dataclass(frozen=True)
class _Search:
    """One search's pattern and limits, the same for every file in it."""

    compiled: regex.Pattern[str]
    deadline: float
    stop: threading.Event | None
    context: int
    first_only: bool

    def halted(self, rel: str = "", number: int = 0) -> str | None:
        """Why the search must end here, if it must."""
        if self.stop is not None and self.stop.is_set():
            return STOPPED
        if time.monotonic() >= self.deadline:
            at = f" at {rel}:{number}" if rel else ""
            return f"[stopped after {MAX_SEARCH_SECONDS:g} s{at}; narrow the pattern, path or glob]"
        return None

    def matches(self, line: str, rel: str, number: int) -> bool:
        """Whether *line* matches; raises :class:`_Halt` when the search must end.

        The match runs outside the GIL (``concurrent``) with a time limit,
        so a pattern that backtracks can neither freeze the daemon nor
        outlive Stop.
        """
        if (halt := self.halted(rel, number)) is not None:
            raise _Halt(halt)
        left = max(self.deadline - time.monotonic(), 0.001)
        try:
            found = self.compiled.search(
                line,
                concurrent=True,
                timeout=left if left < LINE_MATCH_SECONDS else LINE_MATCH_SECONDS,
            )
        except TimeoutError as e:
            raise _Halt(
                self.halted(rel, number)
                or f"[stopped: the pattern took over {LINE_MATCH_SECONDS:g} s on {rel}:{number}. "
                "It backtracks, most likely from nested repeats such as (a+)+ or (a|aa)+; "
                "simplify it]"
            ) from e
        return found is not None

    def file(
        self, rel: str, lines: Iterator[str], out: list[str], room: int
    ) -> tuple[int, str | None]:
        """Count the matching *lines*, and add the first *room* of them to *out*.

        Only the context lines are kept in memory, so a file of any size
        can be searched. The second value is a note when the search ended.
        """
        count = 0
        before: deque[tuple[int, str]] = deque(maxlen=self.context)
        last, left = -1, 0  # the last line printed, and how many more to print
        for i, line in enumerate(lines):
            try:
                found = self.matches(line, rel, i + 1)
            except _Halt as halt:
                return count, str(halt)
            if found:
                count += 1
                if self.first_only:
                    break
                if count <= room:
                    if self.context and out and max(0, i - self.context) > last + 1:
                        out.append("--")
                    out += [f"{rel}-{k + 1}- {_clip(text)}" for k, text in before if k > last]
                    left = self.context + 1
            if left:
                sep = ":" if found else "-"
                out.append(f"{rel}{sep}{i + 1}{sep} {_clip(line)}")
                last, left = i, left - 1
            before.append((i, line))
        return count, None


def grep(
    root: Path,
    pattern: str,
    *,
    glob: str = "",
    case_insensitive: bool = False,
    context: int = 0,
    output_mode: str = "files",
    max_results: int = DEFAULT_MAX_RESULTS,
    include_ignored: bool = False,
    stop: threading.Event | None = None,
) -> str:
    """Search files under *root* (a directory or one file) for *pattern*.

    Setting *stop* ends the search at the next line; it then returns
    :data:`STOPPED`.  A file named as *root* is searched at any size; under
    a folder, what was not searched is named with the reason (TD-5501).
    """
    if output_mode not in OUTPUT_MODES:
        raise _failed(f"output_mode must be one of {', '.join(OUTPUT_MODES)}")
    try:
        compiled = regex.compile(pattern, regex.IGNORECASE if case_insensitive else 0)
    except regex.error as e:
        raise _failed(f"invalid regex {pattern!r}: {e}") from e
    if not root.exists():
        raise _failed(f"path not found: {root}")

    limit = max(1, min(int(max_results or DEFAULT_MAX_RESULTS), MAX_RESULTS_CAP))
    ctx = max(0, min(int(context or 0), MAX_CONTEXT_LINES))
    real_root = root.resolve()

    left_out = LeftOut()
    named = root.is_file()  # asked for by name, so its size is no reason to skip it
    matches_glob = glob_matcher(glob) if glob and not named else (lambda _rel: True)
    if named:
        base, walled = root.parent, real_root.parent
        candidates: Iterator[str] = iter([root.name])
    else:
        base, walled = root, real_root
        candidates = iter_files(
            root, left_out.ignored, left_out.shut, include_ignored=include_ignored
        )

    content = output_mode == "content"
    search = _Search(
        compiled,
        deadline=time.monotonic() + MAX_SEARCH_SECONDS,
        stop=stop,
        context=ctx if content else 0,
        first_only=output_mode == "files",
    )
    lines: list[str] = []
    total = 0  # files (files/count modes) or matching lines (content mode)
    shown = 0  # how many of those made it under the cap
    scanned = 0
    hit_scan_cap = False
    halt: str | None = None

    for rel in candidates:
        halt = halt or search.halted()
        if halt is not None:
            break
        if not matches_glob(rel):
            continue
        if scanned >= MAX_FILES_SCANNED:
            hit_scan_cap = True
            break
        path = base / rel
        # A link may point out of the walled folder; the guard only judged
        # the search root, so follow nothing that leaves it.
        if not _inside(path.resolve(), walled):
            left_out.add(OUTSIDE, rel)
            continue
        try:
            if not path.is_file():
                continue
        except OSError:  # in a folder that can't be entered
            left_out.add(UNREADABLE, rel)
            continue
        scanned += 1
        try:
            with contextlib.closing(_file_lines(path, any_size=named)) as file_lines:
                count, halt = search.file(rel, file_lines, lines, limit - shown if content else 0)
        except NotSearched as e:
            if named:
                raise _failed(f"'{path}' is {e.why}, so it was not searched") from e
            left_out.add(e.why, rel)
            continue
        if content:
            total += count
            shown = min(total, limit)
        elif count:
            total += 1
            if shown < limit:
                shown += 1
                lines.append(f"{rel}:{count}" if output_mode == "count" else rel)
    if halt == STOPPED:
        return STOPPED
    if "./" in left_out.shut:
        raise _failed(f"'{root}' cannot be opened, so it was not searched")

    out = "\n".join(lines) if lines else "(no matches)"
    notes: list[str] = []
    if total > shown:
        unit = "matching lines" if content else "files"
        notes.append(
            f"[truncated: showing the first {shown} of {total} {unit}; "
            "narrow the pattern, path or glob, or raise max_results]"
        )
    if hit_scan_cap:
        notes.append(f"[stopped after scanning {MAX_FILES_SCANNED} files; narrow the path or glob]")
    if halt is not None:
        notes.append(halt)
    # A glob rules out an ignored file it doesn't match, but not a folder.
    left_out.ignored = [n for n in left_out.ignored if n.endswith("/") or matches_glob(n)]
    notes += left_out.notes(root, MAX_FILE_BYTES)
    if notes:
        out += "\n… " + " ".join(notes)
    return out


def _failed(why: str) -> HandlerRefusal:
    """The search could not run: an error result, not an empty one (TD-5501)."""
    return HandlerRefusal("search_failed", f"Error: {why}")
