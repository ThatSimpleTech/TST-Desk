"""The lines of ``audit.key-store-outages``: their fields, written and parsed (TD-5420).

Kept apart from :mod:`tstd.audit_key_store`, which reads and writes the
file, so each stays the size AGENTS.md asks for. A line that does not parse
is None, never raised (review round 4).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from .audit_hash import HEX16, HEX64

# A rowid is at most 19 digits (SQLite's is a signed 64-bit integer): a
# longer run is not one TST Desk wrote, and int() refuses past 4300 digits.
_TOP = re.compile(r"([a-z_]+)=(\d{1,19})")
_SPAN = re.compile(r"([a-z_]+)=(-1|\d{1,19}):(\d{1,19})")
_MARK = re.compile(r"([a-z_]+)=([0-9a-f]{16})")
#: Per table: rows with ``low < rowid <= high`` (no high: still open); a low of
#: -1 also takes in the table's genesis.
Span = tuple[str, int, int | None]


@dataclass(frozen=True)
class Line:
    kind: str
    start: float
    raw: str
    tops: Mapping[str, int]
    marks: Mapping[str, str]
    end: float = 0.0
    #: The spans and marks as written: what the MAC covers.
    signed: str = ""
    key_id: str = ""
    mac: str = ""


def outage_message(start: float, end: float, signed: str) -> str:
    return f"audit outage {start!r} {end!r} {signed}"


def parse_time(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if value == value and abs(value) != float("inf") else None


def tops_text(tops: Mapping[str, int]) -> str:
    return ",".join(f"{t}={n}" for t, n in sorted(tops.items())) or "-"


def parse_tops(text: str) -> dict[str, int] | None:
    if text == "-":
        return {}
    found = [_TOP.fullmatch(part) for part in text.split(",")]
    if not all(found):
        return None
    return {m.group(1): int(m.group(2)) for m in found if m is not None}


def marks_text(marks: Mapping[str, str]) -> str:
    return ",".join(f"{t}={h}" for t, h in sorted(marks.items())) or "-"


def parse_marks(text: str) -> dict[str, str] | None:
    if text == "-":
        return {}
    found = [_MARK.fullmatch(part) for part in text.split(",")]
    if not all(found):
        return None
    return {m.group(1): m.group(2) for m in found if m is not None}


def parse_spans(text: str) -> tuple[Span, ...] | None:
    if text == "-":
        return ()
    found = [_SPAN.fullmatch(part) for part in text.split(",")]
    if not all(found):
        return None
    return tuple((m.group(1), int(m.group(2)), int(m.group(3))) for m in found if m is not None)


def parse_line(raw: str) -> Line | None:
    parts = raw.split(" ")
    start = parse_time(parts[1]) if len(parts) > 1 else None
    if start is None:
        return None
    if parts[0] == "start" and len(parts) == 4:
        tops, marks = parse_tops(parts[2]), parse_marks(parts[3])
        if tops is None or marks is None:
            return None
        return Line("start", start, raw, tops, marks)
    if parts[0] == "window" and len(parts) == 7:
        end, marks = parse_time(parts[2]), parse_marks(parts[4])
        signature = HEX16.fullmatch(parts[5]) and HEX64.fullmatch(parts[6])
        if (
            end is not None
            and marks is not None
            and signature
            and parse_spans(parts[3]) is not None
        ):
            signed = f"{parts[3]} {parts[4]}"
            return Line("window", start, raw, {}, marks, end, signed, parts[5], parts[6])
    return None
