"""The text of an instruction file, as the editor that saved it wrote it (TD-5581).

An ``AGENTS.md`` saved on Windows can be Windows-1252, or UTF-16 from
Notepad and PowerShell 5.1. Read as UTF-8 only it was left out, and the
project's rules were silently not in force.
"""

from __future__ import annotations

import codecs
import io
from pathlib import Path


def read_instructions(path: Path) -> str:
    """*path* as text with ``\\n`` line ends. Raises ``OSError`` or ``UnicodeDecodeError``."""
    return io.StringIO(_decoded(path.read_bytes()), newline=None).read()


def _decoded(raw: bytes) -> str:
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        if b"\0" in raw:
            raise  # no text in any of them
        return raw.decode("cp1252")
