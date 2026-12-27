"""What may differ between two runs of one job, each with its reason. The only such list.

``compare`` puts both recordings into this fixed form first; whatever still differs is a
difference. A new entry needs a reason that holds for every engine, not only for today's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache


@dataclass(frozen=True)
class MayDiffer:
    """A shape in a text that two good runs need not share."""

    #: Written in its place.
    word: str
    shape: str
    why: str
    #: Two runs must use it alike: where one repeats a value, so does the other.
    paired: bool = False


_CLOCK = r"\d\d:\d\d(?::\d\d(?:\.\d+)?)?"

IN_TEXT = (
    MayDiffer(
        "time",
        rf"\d{{4}}-\d\d-\d\d[T ]{_CLOCK}(?:Z|[+-]\d\d:\d\d)?"
        r"|(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day, \d{4}-\d\d-\d\d \d\d:\d\d"
        r"|\b\d{8}T\d{6}Z|\b\d{8}-\d{6}\b"
        r"|\b1[6-9]\d{8}(?:\.\d+)?\b",
        "The two runs are not at the same moment.",
    ),
    MayDiffer(
        "took",
        r'(?<="duration":)\s*[\d.e-]+|(?<="duration_ms":)\s*[\d.e-]+|(?<="latency_ms":)\s*[\d.e-]+',
        "How long a turn or a command took is measured with a clock.",
    ),
    MayDiffer(
        "room",
        r'(?<="free_bytes":)\s*\d+|(?<="size_bytes":)\s*\d+(?=,\s*"target":)',
        "How much is free on the disk, and how long a backup is that has the engine's log in it.",
    ),
    MayDiffer(
        "id",
        # A person's messages have ids the job gives; those are the same in every run.
        r"(?!0{8}-)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"
        r"|\b(?:resp-|mid_)[0-9a-f]{16}\b|\b(?:dev_|run-)[0-9a-f]{12}\b"
        r'|(?<="turn_key":)\s*"[0-9a-f]{32}"|(?<="plan_id":)\s*"[0-9a-f]{16,20}"'
        r'|(?:(?<=artifacts/)|(?<="artifact_id":")|(?<="artifact_id": ")|(?<="id": "))'
        r"(?!0{32})[0-9a-f]{32}\b",
        "The engine makes them up: chats, answers, devices, helpers, files it gives out, "
        "what an undo is about to do, the computer's own name.",
        paired=True,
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
        r'(?<="code":)\s*"[0-9A-Z]{8}"|(?<="display_code":)\s*"[0-9A-Z]{4}-[0-9A-Z]{4}"'
        r'|(?<=&c=)[0-9A-Z]{8}|(?<="qr_svg":)\s*"(?:[^"\\]|\\.)*"',
        "Each phone is paired with a new code; the picture shows the code and the port.",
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
}

#: Messages that are kept in the recording and not compared.
MESSAGES_LEFT_OUT = {
    "ping": "Sent every few seconds by the clock.",
    "session_list": "Pushed a moment after a chat changed, with what else changed meanwhile, so "
    "the clock decides how many come and what those in the middle hold. The one that is compared "
    "is the answer to the last question for it; the runner asks at the end of each job.",
}

#: Messages that are compared apart from the others: with their content and in their own
#: order, but not where they lie between the messages of a chat.
MESSAGES_APART = {
    "user_message_accepted": "The receipt for a person's message. The engine has given the "
    "message to the chat by then, and the chat may begin with it before the receipt is sent.",
}

#: The window's messages and the engine's are compared each in their own order:
#: how they lie between each other is up to the line, which carries both at once.

_ALL = re.compile("|".join(f"(?P<{m.word}>{m.shape})" for m in IN_TEXT))
_PAIRED = {m.word for m in IN_TEXT if m.paired}


@dataclass(frozen=True)
class Steady:
    """A text in its fixed form, and the made-up values that stood in it, in their order."""

    text: str
    values: tuple[str, ...]


#: The same letter many times over, as a job writes it for a long message. It is written shorter,
#: with nothing left out: to look for made-up ids in it took a minute.
_LONG = re.compile(r"(.)\1{199,}")


@cache
def steady(text: str) -> Steady:
    """The fixed form of *text*; each window gets a long chat's messages once more."""
    text = _LONG.sub(lambda run: f"<{run[1]}, {len(run[0])} times>", text)
    values: list[str] = []

    def word(match: re.Match[str]) -> str:
        name = str(match.lastgroup)
        if name in _PAIRED:
            values.append(match.group().strip())
        return f"<{name}>"

    return Steady(_ALL.sub(word, text), tuple(values))


def steady_text(text: str) -> str:
    """The fixed form without the values."""
    return steady(text).text
