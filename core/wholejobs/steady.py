"""What may differ between two runs of one job, each with its reason. The only such list.

``compare`` puts both recordings into this fixed form first; whatever still differs is a
difference. A new entry needs a reason that holds for every engine, not only for today's.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache


@dataclass(frozen=True)
class Span:
    """When a job ran, in seconds since 1970."""

    began: float
    ended: float


#: What is written in the place of the text that was found, or None when it stays as it is.
Form = Callable[[re.Match[str], Span | None], str | None]


@dataclass(frozen=True)
class MayDiffer:
    """A shape in a text that two good runs need not share."""

    #: Written in its place.
    word: str
    shape: str
    why: str
    #: Two runs must use it alike: where one repeats a value, so does the other.
    paired: bool = False
    #: Says more than the word, or that this one is no such thing and stays.
    form: Form | None = None


_CLOCK = r"\d\d:\d\d(?::\d\d(?:\.\d+)?)?"
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def moment(text: str) -> tuple[float, float] | None:
    """The time a text tells, and how many seconds it stands for; None when it is no time.

    A time without a zone is the box's own, and that is UTC.
    """
    if re.fullmatch(r"\d{10}(?:\.\d+)?", text):
        return float(text), 1.0 if len(text) == 10 else 0.0
    day, _, rest = text.rpartition(", ")
    minutes = len(rest) == len("2026-12-27 15:04")
    for shape in ("%Y%m%dT%H%M%SZ", "%Y%m%d-%H%M%S", None):
        try:
            found = datetime.strptime(rest, shape) if shape else datetime.fromisoformat(rest)
        except ValueError:
            continue
        if day and _DAYS[found.weekday()] != day:
            return None
        found = found if found.tzinfo else found.replace(tzinfo=UTC)
        return found.timestamp(), 60.0 if minutes else 1.0
    return None


def _time(match: re.Match[str], span: Span | None) -> str | None:
    """How the time is written, with its zone or without. One outside the run stays."""
    if span:
        told = moment(match.group())
        # The run's own times are whole seconds, and two clocks were read for them.
        if told is None or told[0] + told[1] < span.began - 1 or told[0] > span.ended + 2:
            return None
    written = re.sub(r"\.\d+", "", match.group())
    return f"<time {re.sub(r'[0-9]', '0', re.sub(r'^[A-Z][a-z]+', 'Day', written))}>"


def _took(match: re.Match[str], span: Span | None) -> str | None:
    """More than nothing, and no more than the whole run took."""
    try:
        took = float(match.group())
    except ValueError:
        return None
    in_ms = match.string[: match.start()].endswith('_ms":')
    most = span.ended - span.began + 2 if span else float("inf")
    return "<took>" if 0 < took <= most * (1000 if in_ms else 1) else None


def _some(match: re.Match[str], _span: Span | None) -> str | None:
    """More than nothing."""
    return f"<{match.lastgroup}>" if int(match.group()) > 0 else None


def _picture(match: re.Match[str], _span: Span | None) -> str | None:
    """The picture without where its black fields lie. One with none is no such picture."""
    told = re.sub(r"(?:[mhv]-?\d+(?: -?\d+)?){9,}", "<fields>", match.group())
    return told if "<fields>" in told else None


def _of_a_page(match: re.Match[str], _span: Span | None) -> str | None:
    """The hash of what ``browser_check`` answered. Any other call's stays."""
    return "<hash>" if re.search(r'"name":\s*"browser_check"', match.string) else None


IN_TEXT = (
    MayDiffer(
        "undo_point",
        r'(?<="undo_point":)\s*\d+',
        "The number of a look at the project's files. The first one of a project is the clock's, "
        "and each next one is one more: it looks like a time, and is none.",
        paired=True,
    ),
    MayDiffer(
        "time",
        rf"\d{{4}}-\d\d-\d\d[T ]{_CLOCK}(?:Z|[+-]\d\d:\d\d)?"
        r"|(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day, \d{4}-\d\d-\d\d \d\d:\d\d"
        r"|\b\d{8}T\d{6}Z|\b\d{8}-\d{6}\b"
        r"|\b1[6-9]\d{8}(?:\.\d+)?\b",
        "The two runs are not at the same moment. How a time is written has to be the same, and "
        "only one within the run may differ: another one is what somebody said, or wrong.",
        form=_time,
    ),
    MayDiffer(
        "took",
        r'(?<="duration":)\s*[\d.e-]+|(?<="duration_ms":)\s*[\d.e-]+|(?<="latency_ms":)\s*[\d.e-]+',
        "How long a turn or a command took is measured with a clock. Not nothing, and not longer "
        "than the run.",
        form=_took,
    ),
    MayDiffer(
        "room",
        r'(?<="free_bytes":)\s*\d+|(?<="size_bytes":)\s*\d+(?=,\s*"target":)',
        "How much is free on the disk, and how long a backup is that has the engine's log in it.",
        form=_some,
    ),
    MayDiffer(
        "id",
        # A person's messages have ids the job gives; those are the same in every run.
        r"(?!0{8}-)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"
        r"|\b(?:resp-|mid_)[0-9a-f]{16}\b|\b(?:dev_|run-)[0-9a-f]{12}\b"
        r"|(?<=/work-)[0-9a-f]{8}\b|(?<=tst/wt/)[0-9a-f]{8}\b"
        r"|(?<=-)[0-9a-f]{16}(?=\.tst-desk\.localhost)|(?<=screens/)[0-9a-f]{32}(?=\.)"
        r'|(?<="turn_key":)\s*"[0-9a-f]{32}"|(?<="plan_id":)\s*"[0-9a-f]{16,20}"'
        r'|(?:(?<=artifacts/)|(?<="artifact_id":")|(?<="artifact_id": ")|(?<="id":")|(?<="id": "))'
        r"(?!0{32})[0-9a-f]{32}\b",
        "The engine makes them up: chats, answers, devices, helpers, files it gives out, "
        "what an undo is about to do, the computer's own name, a chat's copy of the project (its "
        "folder and its branch), the address of a page from the disk, a picture of the screen.",
        paired=True,
    ),
    MayDiffer(
        "hash",
        r'(?<="result_hash":)\s*"[0-9a-f]{64}"',
        "What a look at a page answers has the page's address and its pictures' names in it, both "
        "made up. The answer itself is compared where the window and the model get it.",
        form=_of_a_page,
    ),
    MayDiffer(
        "commit",
        r"\b[0-9a-f]{40}\b",
        "The number git gives a commit comes from what is in it, the time too.",
        paired=True,
    ),
    MayDiffer(
        "port",
        r'(?<="port":)\s*\d+|(?<="remote_port":)\s*\d+|(?<=last_port: )\d+|(?<=&p=)\d+',
        "The engine takes a port that is free.",
        paired=True,
    ),
    MayDiffer(
        "code",
        r'(?:(?<="code":)|(?<="display_code":))\s*"[0-9A-Z]{4}-?[0-9A-Z]{4}"'
        r"|(?<=&c=)[0-9A-Z]{8}",
        "Each phone is paired with a new code. The one to type, the one in the link and the one "
        "with a dash are the same one.",
        paired=True,
    ),
    MayDiffer(
        "picture",
        r'(?<="qr_svg":)\s*"(?:[^"\\]|\\.)*"',
        "The picture for a phone's camera shows the code and the port. This is for one that cannot "
        "be read; of any other ``pages.py`` compares what stands in it.",
        paired=True,
        form=_picture,
    ),
    MayDiffer(
        "secret",
        r'(?<="token":)\s*"[0-9a-f]{64}"|(?<="replaces":)\s*"[0-9a-f]{64}"|(?<="key_id":)\s*"[0-9a-f]{16}"'
        r'|(?<=audit-integrity-key-[0-9a-f]{16}":)\s*"[0-9a-f]{64}"'
        r"|(?<=token_sha256: )[0-9a-f]{64}|\A[0-9a-f]{64}\Z",
        "Made up: the token of each start, a phone's key, the key that signs the audit log.",
        paired=True,
    ),
    MayDiffer(
        "chain",
        r'(?<="prev_hash":)\s*"[0-9a-f]{64}"|(?<="row_hash":)\s*"[0-9a-f]{64}"'
        r'|(?<="mac":)\s*"[0-9a-f]{64}"|(?<="digest":)\s*"[0-9a-f]{64}"',
        "A row's hash in the audit log covers the row's time and the row before it.",
        paired=True,
    ),
)

#: Files that are kept in the recording and not compared, as they begin in ``data/``.
FILES_LEFT_OUT = {
    "logs/": "The engine's log for its makers: ports, times, its own words for what it does.",
    "sessions.json.bak": "The list of chats one save earlier. Changes that come close together "
    "share a save, so the clock decides which list that is.",
    "undo/": "How the project's files were, packed, with the times and numbers that the disk gave "
    "them. What comes back from it is looked at by the jobs that take something back.",
}

#: JSON files of ``data/`` are compared by their content, and so is each line of a ``.jsonl``: the
#: order of the fields, blanks and line breaks are the engine's own affair. Not those that match
#: here, nor any other kind of file: they are compared letter for letter, line by line.
FILES_BY_THEIR_LETTERS = {
    "sessions/*/artifacts/*": "A file the work has given out. The person gets this copy back, so "
    "it has to be the file as it was.",
    "*.yaml": "Settings a person opens and changes by hand: the order and the remarks are theirs.",
}

#: Messages that are kept in the recording and not compared one by one.
MESSAGES_LEFT_OUT = {
    "ping": "Sent every few seconds by the clock. How often is told, see ``unasked.py``.",
    "session_list": "Pushed a moment after a chat changed, with what else changed meanwhile, so "
    "the clock decides how many come and what those in the middle hold. The one that is compared "
    "is the answer to the last question for it, which the runner asks at the end of each job, and "
    "in which chats it says something else than the last list before it: that is what a window "
    "still did not know when all was at rest. How many came by themselves is told, too, when it "
    "is no matter of chance, see ``unasked.py``.",
}

#: Messages that are compared one by one where the window asked for them, and not where they came
#: by themselves. What ``session_list`` is told by is told of these, too: in what the answer to
#: the last question, which the runner asks at the end of each job, says something else than the
#: last such message before it.
MESSAGES_PUSHED = {
    "setup_state": "Pushed when something in the settings has changed, a phone has connected or "
    "left, with what else changed meanwhile: the clock decides how many come, where they lie "
    "among the other messages and what those in the middle hold.",
}

#: What a window does not know before it asks and need not: these come with the next change.
ROWS_LEFT_OUT = {
    "event_count": "How many messages a chat has grows without a new list.",
    "updated_at": "So does the time of the last one.",
}

#: Times that lie ahead when a window is told of them. They are compared by how far, to ten seconds.
TIMES_AHEAD = {
    "expires_at": "When a phone's code, or a leave that was given for a while, comes to its end.",
    "hold_until": "How long the engine takes no new work before it is put to rest.",
}

#: Messages that are compared apart from the others: with their content and in their own
#: order, but not where they lie between the messages of a chat.
MESSAGES_APART = {
    "job_draft": "The answer to what a window asks aside, see ``Window.ask``: only that it comes "
    "after the answer before it counts. What is sent unasked may lie on either side of it.",
    "user_message_accepted": "The receipt for a person's message. The engine has given the "
    "message to the chat by then, and the chat may begin with it before the receipt is sent.",
}

#: Messages that are put together when they follow each other in a chat and these fields are the
#: same; the field whose text goes on; and why. The numbers of the later messages are counted
#: as if one had come.
MESSAGES_JOINED = {
    "shell_output": (
        ("tool_call_id", "stream"),
        "chunk",
        "What a command writes is read as it comes: two lines written at once come in one piece "
        "or in two, as the clock has it.",
    ),
}

#: The same for the pieces of an answer, but only from one on that a window got as its chat's
#: past: an engine may send that in one message. What is said while the window looks on comes in
#: the pieces in which the model said it.
PAST_JOINED = {
    "assistant_delta": (("response_id",), "delta"),
    "assistant_reasoning": (("response_id",), "delta"),
}

#: The question for the server's models that no window asked: so long after a start, in seconds,
#: today's engine looks what has become of the models' cards. Whether a job is still going on
#: then is up to the computer. The question is compared apart (``unasked.py``), and what it
#: brought to light, ``card`` and ``detail`` of a model in ``setup_state``, not at all.
CLOCK_ASKS_AFTER_S = 25.0

#: The window's messages and the engine's are compared each in their own order:
#: how they lie between each other is up to the line, which carries both at once.

_ALL = re.compile("|".join(f"(?P<{m.word}>{m.shape})" for m in IN_TEXT))
_ENTRIES = {m.word: m for m in IN_TEXT}


@dataclass(frozen=True)
class Steady:
    """A text in its fixed form, and the made-up values that stood in it, in their order."""

    text: str
    values: tuple[str, ...]


#: The same letter many times over, as a job writes it for a long message. It is written shorter,
#: with nothing left out: to look for made-up ids in it took a minute.
_LONG = re.compile(r"(.)\1{199,}")


@cache
def steady(text: str, span: Span | None = None) -> Steady:
    """The fixed form of *text*; each window gets a long chat's messages once more.

    Without a *span* every time counts as one of the run's own.
    """
    text = _LONG.sub(lambda run: f"<{run[1]}, {len(run[0])} times>", text)
    values: list[str] = []

    def word(match: re.Match[str]) -> str:
        entry = _ENTRIES[str(match.lastgroup)]
        told = entry.form(match, span) if entry.form else f"<{entry.word}>"
        if told is None:
            return match.group()
        if entry.paired:
            value = match.group().strip()
            values.append(re.sub(r'["-]', "", value) if entry.word == "code" else value)
        return told

    return Steady(_ALL.sub(word, text), tuple(values))


def steady_text(text: str) -> str:
    """The fixed form without the values."""
    return steady(text).text
