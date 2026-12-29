"""What the user wrote, word for word, in a compaction summary (TD-5597).

A summary is a model's words, or 200 characters of each message. What the user asked for
in the part it stands for goes under it as they wrote it, and a later summary takes it over
from the one before: after ten summaries it still says what the first message said.

The section may fill a tenth of the model's window (``WINDOW_SHARE``). Over that the longest
messages lose their middle first, and say so; a message is never cut below ``SHORTEST``
characters. Only when even that many of each do not fit, the oldest are counted and no more.
On a window of a few hundred tokens there is no section.

Each message has its number in the chat, as the window counts them, and its length in
characters, so that the section is read back exactly, whatever a message has in it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace

from .context.tokens import TokenCounter

#: The section may fill this part of the window.
WINDOW_SHARE = 10
#: So many characters stay of a message that is cut.
SHORTEST = 60
#: Stands where the middle of a message was.
GAP = " [\u2026] "
WORDS_HEADER = "[What the user wrote, word for word]"
WORDS_MARK = (
    f"\n\n{WORDS_HEADER}\n"
    "Every message of the user that the text above stands for, with its number in the chat and "
    f"its length in characters. Where a long one has{GAP}its middle was left out.\n"
)
_ENTRY = r"(\d+) \((\d+)(?: of (\d+))?\): "
_SAID = re.compile(_ENTRY)
_GONE = re.compile(rf"There was no room for the (\d+) oldest\.(?:\n(?={_ENTRY}))?")


@dataclass(frozen=True)
class Said:
    """One message of the user."""

    #: Which of the chat's messages it is, from 1.
    number: int
    #: What is left of it.
    text: str
    #: The characters it had.
    length: int

    def line(self) -> str:
        cut = f" of {self.length}" if self.length != len(self.text) else ""
        return f"{self.number} ({len(self.text)}{cut}): {self.text}"


@dataclass(frozen=True)
class Words:
    """What the user wrote in the part of the chat that a summary stands for."""

    said: tuple[Said, ...] = ()
    #: The oldest messages of which nothing is left.
    gone: int = 0

    def text(self) -> str:
        """The section as it goes under a summary, empty when there is nothing in it."""
        if not self.said and not self.gone:
            return ""
        lines = [message.line() for message in self.said]
        if self.gone:
            lines.insert(0, f"There was no room for the {self.gone} oldest.")
        return WORDS_MARK + "\n".join(lines)

    def fitted(self, room: int, counter: TokenCounter) -> Words:
        """These words in at most *room* tokens; none where not even the line above them
        fits, on a window of a few hundred."""
        text = self.text()
        tokens = counter.count(text).count
        found = self
        chars = len(text)
        while tokens > room and found.said:
            # The section's characters in proportion, and a little less at every turn: a cut
            # text has other tokens than the whole.
            chars = min(chars * 99 // 100, chars * room // tokens)
            found = self._within(chars)
            text = found.text()
            tokens = counter.count(text).count
        return found if tokens <= room else Words()

    def _within(self, chars: int) -> Words:
        """These words in about *chars* characters, what stands around them counted."""
        said, gone = list(self.said), self.gone
        frame = len(self.text()) - sum(len(one.text) for one in said)
        room = chars - frame
        least = [min(len(one.text), SHORTEST) for one in said]
        while said and sum(least) > room:
            room += len(said[0].line()) - len(said[0].text) + 1
            del said[0], least[0]
            gone += 1
        most = level([len(one.text) for one in said], room)
        cut = tuple(replace(one, text=_cut(one.text, max(most, SHORTEST))) for one in said)
        return Words(cut, gone)


def level(lengths: Sequence[int], room: int) -> int:
    """The greatest length to cut *lengths* to so that they fit into *room*: the longest
    give first, and one that is shorter stays whole."""
    left, room_left = len(lengths), room
    for length in sorted(lengths):
        if length * left > room_left:
            return max(room_left // left, 0)
        room_left -= length
        left -= 1
    return max(lengths, default=0)


def _cut(text: str, limit: int) -> str:
    """*text* with its middle left out. Cut again it loses more of the same middle."""
    if len(text) <= limit:
        return text
    keep = limit - len(GAP)
    end = keep // 2
    return f"{text[: keep - end]}{GAP}{text[len(text) - end :]}"


def find_words(text: str, after: Sequence[str]) -> tuple[int, int, Words] | None:
    """Where the section begins and ends in a summary's *text*, and what it says.

    It is read to its end by the lengths it names, and *after* it comes nothing or one of
    those marks: so a message that holds one of the marks itself changes nothing.
    """
    begin = text.find(WORDS_MARK)
    while begin >= 0:
        at = begin + len(WORDS_MARK)
        gone = 0
        if (none_left := _GONE.match(text, at)) is not None:
            gone, at = int(none_left.group(1)), none_left.end()
        said: list[Said] = []
        while (head := _SAID.match(text, at)) is not None:
            end = head.end() + int(head.group(2))
            whole = text[head.end() : end]
            length = int(head.group(3) or head.group(2))
            said.append(Said(int(head.group(1)), whole, length))
            at = end + 1 if text[end : end + 1] == "\n" and _SAID.match(text, end + 1) else end
            if at == end:
                break
        if (said or gone) and (at == len(text) or any(text.startswith(mark, at) for mark in after)):
            return begin, at, Words(tuple(said), gone)
        begin = text.find(WORDS_MARK, begin + 1)
    return None
