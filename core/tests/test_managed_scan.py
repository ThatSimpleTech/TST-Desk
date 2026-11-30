"""The lines both the daemon and the updater read (TD-5419), from one fixture.

shell/src/updater/managed_tests.rs runs the same cases, so the two
readers cannot drift.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tstd.managed_scan import scan

CASES = Path(__file__).parent / "fixtures" / "managed_scan_cases.txt"


# Characters a text editor would hide, by code point, so no formatter can
# turn an escape into the character itself.
_ESCAPES = (
    ("\\t", chr(0x09)),
    ("\\r", chr(0x0D)),
    ("\\ufeff", chr(0xFEFF)),
    ("\\u0085", chr(0x85)),
    ("\\u2028", chr(0x2028)),
)


def _decode(text: str) -> str:
    for escape, char in _ESCAPES:
        text = text.replace(escape, char)
    return text


def cases() -> list[tuple[str, str, dict[str, Any]]]:
    """Each case's name, text and expected result. Lines before the first
    ``=== `` are the file's own comments; inside a case every line is text."""
    found: list[tuple[str, str, dict[str, Any]]] = []
    name: str | None = None
    body: list[str] = []
    expecting = False
    for line in CASES.read_text(encoding="utf-8").split("\n"):
        if line.startswith("=== "):
            name, body, expecting = line[4:], [], False
        elif name is None:
            continue
        elif line == "--- expect":
            expecting = True
        elif expecting:
            text = _decode("\n".join(body) + ("\n" if body else ""))
            found.append((name, text, json.loads(line)))
            name, expecting = None, False
        else:
            body.append(line)
    return found


@pytest.mark.parametrize(("name", "text", "want"), cases(), ids=[c[0] for c in cases()])
def test_every_case(name: str, text: str, want: dict[str, Any]) -> None:
    got = scan(text)
    assert got.automatic == want["automatic"], name
    assert got.channel_pin == want["channel_pin"], name
    assert bool(got.updates_problem) is want["updates_problem"], (name, got.updates_problem)
    assert got.network == want["network"], name
    assert bool(got.network_problem) is want["network_problem"], (name, got.network_problem)


def test_the_fixture_has_every_case() -> None:
    assert len(cases()) == 33
