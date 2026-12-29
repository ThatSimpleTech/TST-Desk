"""The text of an instruction file, as the editor that saved it wrote it (TD-5581).

An ``AGENTS.md`` saved on Windows can be Windows-1252, or UTF-16 from
Notepad and PowerShell 5.1. Read as UTF-8 only it was left out, and the
project's rules were silently not in force. A file in another code page still
is, with a line in the log: a guess would garble its words (TD-5605).
"""

from __future__ import annotations

import codecs
import io
import re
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
        mended = _with_bad_bytes(raw)
        if mended is not None:
            return mended
        text = raw.decode("cp1252")
        if not _western(text):
            raise  # another code page: read as this one its words would be garbled
        return text


def _with_bad_bytes(raw: bytes) -> str | None:
    """UTF-8 text a few other bytes got into: only those are read as Windows-1252."""
    text = raw.decode("utf-8-sig", "surrogateescape")
    bad = sum("\udc80" <= ch <= "\udcff" for ch in text)
    if bad >= sum(ch > "\x7f" for ch in text) - bad:
        return None

    def single(ch: str) -> str:
        if not "\udc80" <= ch <= "\udcff":
            return ch
        return bytes([ord(ch) - 0xDC00]).decode("cp1252", "replace")

    return "".join(map(single, text))


#: The letters beyond ASCII of the languages Windows-1252 was made for, by language.
_ALPHABETS = [
    set(letters)
    for letters in (
        "äöüßé",
        "àâæçéèêëîïôœùûüÿ",
        "áéíñóúü",
        "ãáâàçéêíóôõúü",
        "àèéìíîòóùú",
        "áéíóúàèëïöü",
        "àçèéíïóòúü",
        "åäöæøéüàó",
        "áðéíóúýþæö",
    )
]


def _western(text: str) -> bool:
    """Whether the letters in *text* are those of one of these languages.

    Cyrillic, Chinese or Polish text in its own code page has other bytes for
    its letters, and read as Windows-1252 they are a mix no language has
    (TD-5605). A name or two from another language does no harm.
    """
    if re.search(r"[^\W\d_][\xa1\xb3\xb9\xbc-\xbf][^\W\d_]", text):
        return False  # "¿" and the like between two letters
    plain = sum(ch.isascii() and ch.isalpha() for ch in text)
    if sum(not ch.isascii() for ch in text) > plain:
        return False
    letters = [ch for ch in text.lower() if not ch.isascii() and ch.isalpha() and ch not in "µªº"]
    if len(letters) <= plain / 50:
        return True
    return any(sum(ch in own for ch in letters) >= 0.9 * len(letters) for own in _ALPHABETS)
