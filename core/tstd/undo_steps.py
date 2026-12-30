"""One file's changes since a point, and whose words are in them (TD-5585).

Who took out what somebody else wrote is told by the lines. They are compared
without their blanks, so that an indented one is known again. Of a file that is
no text only the whole content is.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

from .undo_who import By

#: Whose changes a person takes back without being asked: this chat's own.
OWN: frozenset[By] = frozenset({"this", "running"})
#: And whose stay in a file that both changed.
OTHERS: frozenset[By] = frozenset({"hand", "other_chat"})


#: What a content consists of.
Words = frozenset[int]


@dataclass(frozen=True)
class Step:
    """One change of one file with its bytes before and after, to take single changes out.

    One of them is None when it is no small file: it wasn't there, is a link,
    is big, or was not kept. ``stands`` is what the store has for each of them.
    ``made`` and ``gone`` say that there was nothing before, or is nothing after.
    ``alone``: nobody but this chat had a call open,
    and all that speaks against it is that the person had typed in the file.
    """

    point: int
    by: By
    before: bytes | None
    after: bytes | None
    stands: tuple[bytes | None, bytes | None]
    made: bool = False
    gone: bool = False
    alone: bool = False


def words_of(content: bytes) -> Words:
    """The lines of a content, or itself when it is no text."""
    if b"\0" in content[:8000]:
        return frozenset({hash(hashlib.blake2b(content).digest())})
    lines = (b"".join(line.split()) for line in content.splitlines())
    return frozenset(hash(line) for line in lines if _says_something(line))


def _says_something(line: bytes) -> bool:
    """Not an empty line, or one with a bracket only: any file may have that."""
    return line.isalnum() or any(c.isalnum() for c in line.decode(errors="replace"))


def _sides(step: Step) -> tuple[Words, Words]:
    before, after = (
        words_of(text) if text is not None else frozenset(() if stands is None else {hash(stands)})
        for text, stands in zip((step.before, step.after), step.stands, strict=True)
    )
    return before, after


def words_before(step: Step) -> Words:
    return _sides(step)[0]


def words_of_others(steps: Sequence[Step]) -> Words:
    """What others certainly wrote in *steps*, less what they took out again themselves."""
    wrote: Words = frozenset()
    for step in steps:
        if step.by in OTHERS:
            before, after = _sides(step)
            wrote = (wrote - (before - after)) | (after - before)
    return wrote


def _taken(steps: Sequence[Step]) -> Iterator[tuple[int, Words]]:
    """The steps that are or may be this chat's, each with the others' words that it took out."""
    for i, step in enumerate(steps):
        if step.by not in OTHERS:
            before, after = _sides(step)
            if taken := (before - after) & words_of_others(steps[:i]):
                yield i, taken


def took_words(steps: Sequence[Step]) -> int | None:
    """The last step, maybe this chat's, that took out words of others which aren't back."""
    now = _sides(steps[-1])[1]
    return next((i for i, taken in reversed([*_taken(steps)]) if taken - now), None)


def surely_ours(steps: Sequence[Step]) -> list[Step]:
    """*steps*, with those as this chat's own that nobody else had a call open for, and
    that took out what others certainly wrote."""
    ours = {i for i, _ in _taken(steps) if steps[i].alone}
    return [replace(step, by="this") if i in ours else step for i, step in enumerate(steps)]


def threw_away(steps: Sequence[Step]) -> bool:
    """Whether the last step, a putting back, left nothing of others behind that was taken out
    before it: then the person had seen all that is gone now."""
    before, after = _sides(steps[-1])
    return words_of_others(steps[:-1]) <= before | after


__all__ = [
    "OTHERS",
    "OWN",
    "Step",
    "Words",
    "surely_ours",
    "threw_away",
    "took_words",
    "words_before",
    "words_of",
    "words_of_others",
]
