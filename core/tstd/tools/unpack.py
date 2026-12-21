"""Unpacking a compressed web page a piece at a time (TD-5501).

httpx unpacks each chunk that arrives in one go. One 64 KB chunk can hold
64 MB, and a page packed twice fits hundreds of megabytes in under a
kilobyte, so a reader that stops at its cap had already filled the memory by
the time it could count. Here no step hands out more than :data:`PIECE`.
"""

from __future__ import annotations

import zlib
from collections.abc import Iterator

#: What :class:`Unpacker` can undo, for the request's ``Accept-Encoding``.
ACCEPTED = "gzip, deflate"
#: The most one step unpacks, in bytes.
PIECE = 65_536

_GZIP = zlib.MAX_WBITS | 16
_ZLIB = zlib.MAX_WBITS
_BARE = -zlib.MAX_WBITS


class _Layer:
    """One ``Content-Encoding``."""

    def __init__(self, name: str) -> None:
        # "deflate" is told apart by its first two bytes: some servers send
        # it without the wrapper the name stands for.
        self._stream = zlib.decompressobj(_GZIP) if name == "gzip" else None
        self._head = b""

    def take(self, data: bytes) -> tuple[bytes, bytes, bool]:
        """Up to :data:`PIECE` unpacked bytes, the input left, and whether
        to come back with it. Raises ``zlib.error``."""
        if self._stream is None:
            self._head += data
            if len(self._head) < 2:
                return b"", b"", False
            data, self._head = self._head, b""
            self._stream = zlib.decompressobj(_ZLIB if _wrapped(data) else _BARE)
        out = self._stream.decompress(data, PIECE)
        rest = self._stream.unconsumed_tail
        # A full piece may leave more inside the stream with no input left.
        return out, rest, bool(rest) or len(out) == PIECE


def _wrapped(data: bytes) -> bool:
    """Whether *data* starts with the zlib header (RFC 1950, section 2.2)."""
    return data[0] & 0x0F == zlib.DEFLATED and int.from_bytes(data[:2], "big") % 31 == 0


class Unpacker:
    """Undoes the *encodings* a response's ``Content-Encoding`` names, in its order."""

    def __init__(self, encodings: list[str]) -> None:
        # The last one named was put on last, so it comes off first.
        self._layers = [
            _Layer(name)
            for name in (each.strip().lower() for each in reversed(encodings))
            if name in ("gzip", "deflate")
        ]

    def feed(self, data: bytes) -> Iterator[bytes]:
        """*data* unpacked, lazily: a caller that stops costs nothing more.

        Raises ``zlib.error`` for data that is not what its header says.
        """
        todo = [(0, data)]
        while todo:
            at, packed = todo.pop()
            if at == len(self._layers):
                yield packed
                continue
            out, rest, more = self._layers[at].take(packed)
            if more:
                todo.append((at, rest))
            if out:
                todo.append((at + 1, out))
