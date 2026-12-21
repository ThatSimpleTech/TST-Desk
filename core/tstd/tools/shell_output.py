"""What the model sees of a command's output (TD-5495).

The end of a test run or a build is where the answer is, so an output too
long for the result keeps its start and its end, and the line between them
names the file that has all of it (:mod:`tstd.full_output`).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..full_output import FullOutput
from .results import call_result_chars
from .search import MAX_FILE_BYTES

#: How much of a stream's end is kept, at most.
TAIL_CHARS = 16_000


@dataclass
class StreamCapture:
    """What is kept in memory of one output stream: its start and its end.

    ``tail`` is the stream's last ``TAIL_CHARS`` even past the cap, so build
    and test errors and out-of-memory notes at the end of a long output are
    preserved rather than dropped. ``full`` takes all of the text.
    """

    cap: int
    full: FullOutput | None = None
    parts: list[str] = field(default_factory=list)
    total: int = 0
    seen: int = 0
    truncated: bool = False
    tail: str = ""

    async def add(self, text: str) -> str | None:
        """Take *text*; return the part of it to emit, or None past the cap.

        Reading continues past the cap (the pipe must drain or the child
        blocks); only this buffer and event emission stop.
        """
        kept = self._keep(text)
        if kept is not None:
            self.parts.append(kept)
        # Last: a result built while this waits already has the text.
        if self.full is not None:
            await self.full.add(text)
        return kept

    def _keep(self, text: str) -> str | None:
        self.seen += len(text)
        self.tail = (self.tail + text)[-TAIL_CHARS:]
        if self.truncated:
            return None
        room = self.cap - self.total
        if len(text) > room:
            self.truncated = True
            if room <= 0:
                return None
            self.total = self.cap
            return text[:room]
        self.total += len(text)
        return text

    @property
    def text(self) -> str:
        return "".join(self.parts)


def split_room(room: int) -> tuple[int, int]:
    """How many of *room* characters show an output's start, and its end."""
    end = min(TAIL_CHARS, max(0, room) // 2)
    return max(0, room) - end, end


def cut_marker(left_out: int, total: int, full: FullOutput | None, problem: str | None) -> str:
    """The line where text was left out, naming the file that has all of it."""
    if full is None or problem is not None:
        where = f"the full output could not be saved: {problem or 'no scratch folder'}"
    else:
        where = f"the full output is in {full.path.as_posix()}"
        if full.size > MAX_FILE_BYTES:
            where += ", too big for fs_grep: use fs_read with an offset, or grep in the shell"
    return f"… [truncated: {left_out} of {total} characters are left out here; {where}]"


async def _fitted(capture: StreamCapture, room: int) -> str:
    """The stream's text in *room* characters, its marker included."""
    if capture.seen <= min(room, capture.cap):
        return capture.text or "(empty)"
    full = capture.full
    problem = await full.save(ended=True) if full is not None else None
    # The marker with the longest numbers it can have, so the text always fits.
    longest = len(cut_marker(capture.seen, capture.seen, full, problem)) + 2
    start, end = split_room(min(room - longest, capture.cap))
    head = capture.text[:start]
    tail = capture.tail[-end:] if end else ""
    marker = cut_marker(capture.seen - len(head) - len(tail), capture.seen, full, problem)
    return f"{head}\n{marker}\n{tail}"


async def format_result(
    header: str, exit_code: int | None, out: StreamCapture, err: StreamCapture, note: str = ""
) -> str:
    """Build the model-facing result string, inside the call's result cap.

    *note* sits under the exit code, ahead of the streams (TD-5009). A command
    that is still running as a job has no exit code yet. Each stream gets half
    of the room, and what one does not need goes to the other, so the end of
    stderr shows however long stdout is.
    """
    top = [header] if header else []
    if exit_code is not None:
        top.append(f"exit code: {exit_code}")
    if note:
        top.append(note)
    labels = ("── stdout ──", "── stderr ──")
    cap = call_result_chars()
    # Each line's own line break, and "(empty)" for a stream with no text.
    around = sum(len(line) + 1 for line in (*top, *labels)) + 2 * len("(empty)\n")
    room = max(0, cap - around) if cap else 2 * (out.cap + err.cap)
    half = room // 2
    out_room = room - min(half, err.seen)
    err_room = room - min(half, out.seen)
    streams = (await _fitted(out, out_room), await _fitted(err, err_room))
    return "\n".join([*top, labels[0], streams[0], labels[1], streams[1]])
