"""Write every copy of the wire messages from ``core/tstd/protocol.py`` (TD-5566).

    uv run python scripts/generate_protocol.py            # write them
    uv run python scripts/generate_protocol.py --check    # fail when one is out of date

Run it after any change to a message. The copies are never edited by hand;
``protocol_copies/__init__.py`` says where in Python each part comes from.
"""

from __future__ import annotations

import argparse
import difflib
import sys
from collections.abc import Callable
from pathlib import Path

from generate_protocol_fixtures import write_samples
from protocol_copies.guide import write_guide
from protocol_copies.schema import write_schema
from protocol_copies.source import Wire, read_wire
from protocol_copies.typescript import write_typescript

REPO = Path(__file__).resolve().parent.parent.parent

#: Each copy kept in git, and what writes it from the messages and its old text.
COPIES: dict[str, Callable[[Wire, str], str]] = {
    "docs/protocol.schema.json": lambda wire, _: write_schema(wire),
    "docs/architecture.md": write_guide,
    "ui/src/lib/protocol-fixtures.json": lambda wire, _: write_samples(wire),
    "ui/src/lib/protocol.ts": lambda wire, _: write_typescript(wire),
}


def written() -> dict[str, tuple[str, str]]:
    """Each copy's path, with its text now and the text the script writes."""
    wire = read_wire()
    out = {}
    for name, write in COPIES.items():
        path = REPO / name
        now = path.read_text(encoding="utf-8") if path.exists() else ""
        out[name] = (now, write(wire, now))
    return out


def first_difference(now: str, new: str, lines: int = 12) -> str:
    """The first lines that differ, enough to see which message it is."""
    diff = difflib.unified_diff(
        now.splitlines(), new.splitlines(), "in the repo", "from protocol.py", lineterm="", n=1
    )
    return "\n".join(line[:200] for _, line in zip(range(lines), diff, strict=False))


def main(argv: list[str] | None = None) -> int:
    """Write the copies, or with ``--check`` only say which are out of date."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--check", action="store_true", help="write nothing; fail on a difference")
    args = parser.parse_args(argv)
    stale = {name: texts for name, texts in written().items() if texts[0] != texts[1]}
    for name, (now, new) in stale.items():
        if args.check:
            print(f"{name} is not what core/tstd/protocol.py says:\n{first_difference(now, new)}\n")
        else:
            (REPO / name).write_text(new, encoding="utf-8", newline="\n")
            print(f"wrote {name}")
    if args.check and stale:
        print("Run `uv run python scripts/generate_protocol.py` in core/ and commit the result.")
        return 1
    if not stale:
        print(f"up to date: {', '.join(COPIES)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
