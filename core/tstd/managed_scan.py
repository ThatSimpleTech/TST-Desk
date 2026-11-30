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
- A *top* line starts with neither a space, a tab nor ``#``. A line that
  is empty or only a comment is skipped everywhere. Any other line is a
  *body* line and belongs to the block of the top line above it.
- ``updates:`` is a top line with nothing after the colon but a comment,
  ``~`` or ``null``. Its body lines are ``automatic: <word>`` and
  ``channel_pin: "<line>"``, each once, all at one indent. ``updates``
  as a key anywhere else (quoted, indented, in braces) is a problem. A word is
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
    match = re.fullmatch(r"([A-Za-z0-9_.]+)[ \t]*:(.*)", body)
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


def _other_updates_key(lines: list[str]) -> bool:
    """Whether ``updates`` is a key anywhere but a top ``updates:`` line:
    quoted, indented or inside braces. Read as nothing it would fail open,
    so it is a problem instead (review round 5)."""
    for line in lines:
        if _skipped(line):
            continue
        if _is_top(line) and (parsed := _key_line(line)) is not None and parsed[0] == "updates":
            continue
        # Not in a trailing comment.
        cut = line.find(" #")
        if cut < 0:
            cut = line.find("\t#")
        if cut >= 0:
            line = line[:cut]
        at = line.find("updates")
        while at >= 0:
            before = at - 1
            if before >= 0 and line[before] in "'\"":
                before -= 1
            after = at + len("updates")
            if after < len(line) and line[after] in "'\"":
                after += 1
            while after < len(line) and line[after] in " \t":
                after += 1
            bounded = before < 0 or not (
                line[before].isascii() and (line[before].isalnum() or line[before] in "_.")
            )
            if bounded and after < len(line) and line[after] == ":":
                return True
            at = line.find("updates", at + 1)
    return False


def scan(text: str) -> Scan:
    """The updates block and the pinned network keys, by the rule above."""
    lines = _lines(text)
    automatic, pin, problem = _updates(_blocks(lines, "updates"))
    if not problem and _other_updates_key(lines):
        automatic, pin, problem = None, None, "write updates: as a block at the start of a line"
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


def _network(blocks: list[tuple[str, list[str]]]) -> tuple[dict[str, str | None], str]:
    pins: dict[str, str | None] = {}
    if len(blocks) != 1:
        return pins, ""  # none, or several (the daemon's YAML reader refuses those)
    rest, body = blocks[0]
    if not _empty_head(rest):
        return pins, ""  # a flow lock: the daemon compares and refuses network keys
    base = _indent(body[0]) if body else ""
    under_network = False
    for line in body:
        indent = _indent(line)
        parsed = _key_line(line)
        if indent == base:
            under_network = False
            if parsed is None:
                continue
            name, value_text = parsed
            if name == "network":
                if not _empty_head(value_text):
                    return {}, "write network locks as lines"
                under_network = True
            elif name.startswith("network."):
                key = name.removeprefix("network.")
                if key not in _NETWORK or not _pin_value(pins, key, value_text):
                    return {}, f"lock.{name} cannot be read"
        elif under_network and len(indent) > len(base) and parsed is not None:
            if parsed[0] not in _NETWORK or not _pin_value(pins, parsed[0], parsed[1]):
                return {}, f"lock.network.{parsed[0]} cannot be read"
    return pins, ""


def _pin_value(pins: dict[str, str | None], key: str, raw: str) -> bool:
    value = _value(raw)
    if value is None or key in pins:
        return False
    text, quoted = value
    # Empty means none, as the daemon reads it, quoted or not (round 5).
    pins[key] = None if (text == "" or (not quoted and text in _UNSET)) else text
    return True
