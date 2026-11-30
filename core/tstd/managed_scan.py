"""The policy file's lines the desktop updater reads too, read the same way (TD-5419).

The daemon reads policy.yaml as YAML; the updater (shell/src/updater/
managed.rs) reads the same file in another language, and two YAML readers
disagree on odd files (tags, merge keys, document markers, a byte-order
mark, line breaks: review rounds 3 and 4). So the parts both act on, the
``updates:`` block and the ``network`` keys pinned under ``lock:``, are
read by this one line rule, written twice and pinned by one fixture file
(core/tests/fixtures/managed_scan_cases.txt) that both test suites run.

The rule:

- A leading byte-order mark is dropped; lines end at ``\\n`` (a ``\\r``
  before it is dropped). Nothing else is a line break.
- A *top* line starts with neither a space, a tab nor ``#``. Every top
  line is a plain ``key:`` (letters, digits, ``_ . -``), ``---``, ``...``
  or a ``%`` directive, and the file does not start indented; otherwise
  the updates block is a problem (a top-level key could hide in YAML's
  other forms). A line that
  is empty or only a comment is skipped everywhere. Any other line is a
  *body* line and belongs to the block of the top line above it.
- ``updates:`` is a top line with nothing after the colon but a comment,
  ``~`` or ``null``. Its body lines are ``automatic: <word>`` and
  ``channel_pin: "<line>"``, each once, all at one indent. A word is
  true/false, yes/no, on/off, y/n, t/f, quoted or not; a pin is quoted
  digits ``A`` or ``A.B``, optionally ending ``.x``. ``~``, ``null`` or
  nothing (unquoted) leaves a key unset. Anything else, a second
  ``updates:``, or any other form of the block is a problem: automatic
  updates are off.
- Under ``lock:`` (a top line with nothing after the colon but a comment),
  the lines ``network.proxy: v`` and ``network.ca_file: v`` at the block's
  first indent, or ``network:`` there with ``proxy: v`` / ``ca_file: v``
  deeper under it, pin those keys. ``v`` is a quoted or plain value; an
  empty one, or plain ``~``/``null``/``Null``/``NULL``, pins it to none.
  A ``network`` key written any other way is a problem.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

TRUE = frozenset({"on", "t", "true", "y", "yes"})
FALSE = frozenset({"off", "f", "false", "n", "no"})
_UNSET = frozenset({"", "~", "null", "Null", "NULL"})
_PIN = re.compile(r"[0-9]+(\.[0-9]+)?")
_NETWORK = ("proxy", "ca_file")


@dataclass(frozen=True)
class Scan:
    """What the updater acts on, from the file's lines."""

    automatic: bool | None = None
    channel_pin: str | None = None
    # Why the updates block cannot be read; automatic updates are off then.
    updates_problem: str = ""
    # network.<key> -> the pinned value (None: pinned to none).
    network: dict[str, str | None] = field(default_factory=dict)
    network_problem: str = ""


def _lines(text: str) -> list[str]:
    text = text.removeprefix(chr(0xFEFF))  # a byte-order mark, by code point
    return [line.removesuffix("\r") for line in text.split("\n")]


def _skipped(line: str) -> bool:
    stripped = line.strip(" \t")
    return not stripped or stripped.startswith("#")


def _is_top(line: str) -> bool:
    return not _skipped(line) and line[0] not in " \t"


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip(" \t"))]


def _value(raw: str) -> tuple[str, bool] | None:
    """``(value, quoted)`` of a line's value with any trailing comment
    dropped, or None when it is not one plain or quoted scalar."""
    raw = raw.strip(" \t")
    if raw[:1] in ("'", '"'):
        end = raw.find(raw[0], 1)
        if end < 0:
            return None
        rest = raw[end + 1 :].strip(" \t")
        if rest and not rest.startswith("#"):
            return None
        if raw[0] == '"' and "\\" in raw[1:end]:
            return None  # YAML would read an escape this rule does not (round 9)
        return raw[1:end], True
    cut = raw.find(" #")
    if cut < 0:
        cut = raw.find("\t#")
    plain = (raw[:cut] if cut >= 0 else raw).strip(" \t")
    if plain.startswith("#"):
        plain = ""
    if any(c in plain for c in "{}[],&*!|>%@`") or plain.startswith(("-", "?", ":")):
        return None
    return plain, False


def _key_line(line: str) -> tuple[str, str] | None:
    """``(key, rest)`` of ``key: rest``, or None."""
    body = line.strip(" \t")
    match = re.fullmatch(r"([A-Za-z0-9_.-]+)[ \t]*:(.*)", body)
    if match is None or (match.group(2) and match.group(2)[0] not in " \t"):
        return None
    return match.group(1), match.group(2)


def _blocks(lines: list[str], key: str) -> list[tuple[str, list[str]]]:
    """``(rest after the colon, body lines)`` for each top line ``key:``."""
    found: list[tuple[str, list[str]]] = []
    current: list[str] | None = None
    for line in lines:
        if _skipped(line):
            continue
        if _is_top(line):
            current = None
            parsed = _key_line(line)
            if parsed is not None and parsed[0] == key:
                current = []
                found.append((parsed[1], current))
        elif current is not None:
            current.append(line)
    return found


def _empty_head(rest: str) -> bool:
    value = _value(rest)
    return value is not None and not value[1] and value[0] in _UNSET


# Line breaks YAML knows besides \n (a \r before \n is dropped first). A
# file with one could hide a key from this rule, so it reads as nothing
# here: a problem for both parts (review round 7).
_OTHER_BREAKS = ("\r", chr(0x85), chr(0x2028), chr(0x2029))


def _marker(line: str) -> bool:
    """``---`` or ``...``, alone or with a comment; or a ``%`` directive."""
    if line.startswith("%"):
        return True
    if not line.startswith(("---", "...")):
        return False
    rest = line[3:]
    return not rest.strip(" \t") or (rest[:1] in (" ", "\t") and rest.strip(" \t")[:1] == "#")


def _top_level_problem(lines: list[str]) -> str:
    """Why the file's top level is not plain ``key:`` lines, or "".

    YAML can hide a top-level ``updates`` in many forms (quoted, escaped,
    an explicit ``?`` key, a flow root, an indented root, an indented root
    after ``---``: review rounds 5 to 7). The only top-level keys are lock,
    allow and updates, so a top level of plain keys loses nothing, and
    anything else turns automatic updates off rather than read as nothing.
    """
    under_key = False
    for line in lines:
        if _skipped(line):
            continue
        if not _is_top(line):
            if not under_key:
                return "an indented line belongs under a plain key"
            continue
        if _marker(line):
            under_key = False
            continue
        if _key_line(line) is None:
            return "every top-level line must be a plain key such as updates:"
        under_key = True
    return ""


def scan(text: str) -> Scan:
    """The updates block and the pinned network keys, by the rule above."""
    lines = _lines(text)
    if any(mark in line for line in lines for mark in _OTHER_BREAKS):
        why = "the file breaks lines with something other than a newline"
        return Scan(updates_problem=why, network_problem=why)
    automatic, pin, problem = _updates(_blocks(lines, "updates"))
    if not problem and (top := _top_level_problem(lines)):
        automatic, pin, problem = None, None, top
    network, network_problem = _network(_blocks(lines, "lock"))
    return Scan(automatic, pin, problem, network, network_problem)


def _updates(blocks: list[tuple[str, list[str]]]) -> tuple[bool | None, str | None, str]:
    if not blocks:
        return None, None, ""
    if len(blocks) > 1:
        return None, None, "updates: appears more than once"
    rest, body = blocks[0]
    if not _empty_head(rest):
        return None, None, "write updates: as indented lines"
    seen: dict[str, tuple[str, bool]] = {}
    indent = _indent(body[0]) if body else ""
    for line in body:
        parsed = _key_line(line)
        if (
            _indent(line) != indent
            or parsed is None
            or parsed[0] not in ("automatic", "channel_pin")
        ):
            return None, None, "updates: holds only automatic and channel_pin, one per line"
        value = _value(parsed[1])
        if value is None or parsed[0] in seen:
            return None, None, f"updates.{parsed[0]} cannot be read"
        seen[parsed[0]] = value
    automatic: bool | None = None
    if "automatic" in seen:
        word, quoted = seen["automatic"]
        if not quoted and word in _UNSET:
            automatic = None
        elif word.lower() in TRUE | FALSE:
            automatic = word.lower() in TRUE
        else:
            return None, None, "updates.automatic must be true or false"
    pin: str | None = None
    if "channel_pin" in seen:
        raw, quoted = seen["channel_pin"]
        if not quoted and raw in _UNSET:
            pin = None
        elif quoted and _PIN.fullmatch(raw.removesuffix(".x")):
            pin = raw.removesuffix(".x")
        else:
            return None, None, 'updates.channel_pin is a quoted release line such as "0.5"'
    return automatic, pin, ""


def _flow_empty(raw: str) -> bool:
    """``{}``, with or without a trailing comment."""
    cut = raw.find(" #")
    if cut < 0:
        cut = raw.find("\t#")
    return (raw[:cut] if cut >= 0 else raw).strip(" \t") == "{}"


def _network(blocks: list[tuple[str, list[str]]]) -> tuple[dict[str, str | None], str]:
    """The pinned network keys. After one, no line may continue it, nest
    under it or be anything but another plain lock key: YAML would read a
    value this rule cannot (review round 8)."""
    pins: dict[str, str | None] = {}
    if len(blocks) != 1:
        return pins, ""  # none, or several (the daemon's YAML reader refuses those)
    rest, body = blocks[0]
    if not _empty_head(rest):
        return pins, ""  # a flow lock: the daemon compares and refuses network keys
    base = _indent(body[0]) if body else ""
    state = "other"  # "leaf" after network.<key>, "block" inside network:
    child: str | None = None
    for line in body:
        indent = _indent(line)
        parsed = _key_line(line)
        if indent == base:
            if parsed is None:
                # Under a mapping every line at this indent is a key; anything
                # else (a | block, a list) means YAML reads lock otherwise.
                return {}, "lock: holds a line that is not a key"
            name, value_text = parsed
            state, child = "other", None
            if name == "network":
                if _flow_empty(value_text):
                    continue  # an empty map pins nothing (review round 7)
                if not _empty_head(value_text):
                    return {}, "write network locks as lines"
                state = "block"
            elif name.startswith("network."):
                key = name.removeprefix("network.")
                if key not in _NETWORK or not _pin_value(pins, key, value_text):
                    return {}, f"lock.{name} cannot be read"
                state = "leaf"
        elif state == "leaf" or (state == "block" and len(indent) <= len(base)):
            return {}, "a network lock continues on another line"
        elif state == "block":
            child = indent if child is None else child
            if indent != child or parsed is None or parsed[0] not in _NETWORK:
                return {}, "lock.network holds only proxy and ca_file, one per line"
            if not _pin_value(pins, parsed[0], parsed[1]):
                return {}, f"lock.network.{parsed[0]} cannot be read"
            state = "block"
    return pins, ""


def _pin_value(pins: dict[str, str | None], key: str, raw: str) -> bool:
    value = _value(raw)
    if value is None or key in pins:
        return False
    text, quoted = value
    # Empty means none, as the daemon reads it, quoted or not (round 5).
    pins[key] = None if (text == "" or (not quoted and text in _UNSET)) else text
    return True
