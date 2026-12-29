"""The text of a compaction summary (TD-405, TD-5109, TD-5122, TD-5128).

A summary is one system message in four parts:

1. The core: ``_SUMMARY_HEADER`` with the user turns it stands for, the
   guidance it was given, then either the worker's structured summary
   (TD-5128) or the deterministic extractive one: the last summary a model
   wrote, whole, and the messages since then, shortened, under
   ``_SHORTENED_HEADER`` (TD-5519).
2. What the user wrote in the part it stands for, word for word
   (TD-5597, :mod:`tstd.compaction_words`).
3. What was still current when it was written (TD-5122), under
   ``_CARRY_HEADER``.
4. The files read again after the compaction (TD-5128), under
   ``_FILES_HEADER``.

A later compaction that folds this summary in keeps only the core and
takes the user's words over: the
carried text and the files are fresh copies each time, so an old copy
would only repeat them, or be stale.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .compaction_words import WORDS_HEADER, Words, find_words
from .provider import ChatMessage, content_as_text

# Extractive summary: each dropped message contributes at most this many
# chars, and all of them together at most _SUMMARY_MAX_CHARS. A model's
# earlier summary is beside that, whole (TD-5519).
_SUMMARY_CHARS_PER_MESSAGE = 200
_SUMMARY_MAX_CHARS = 2_000
# A dropped message that mentions the guidance keeps this much (TD-5109).
_SUMMARY_CHARS_ON_TOPIC = 600
_SUMMARY_HEADER = "[Earlier conversation compacted]"
# The header line with the user turns the summary stands for (TD-5109).
_SUMMARY_TURNS = re.compile(re.escape(_SUMMARY_HEADER) + r" \((\d+) user turns?\)")
# The messages of an extractive summary go under this line (TD-5519), so that
# the next one can tell them from the summary a model wrote.
_SHORTENED_HEADER = "[Messages, shortened; the oldest may be left out]"
_SHORTENED_MARK = f"\n{_SHORTENED_HEADER}\n"
# What a summary carries as still current goes under this line (TD-5122).
_CARRY_HEADER = "[Kept across compaction]"
_CARRY_MARK = f"\n\n{_CARRY_HEADER}\n"
# The files read again after compaction go under this line (TD-5128).
_FILES_HEADER = "[Recent files, read again after compaction]"
_FILES_MARK = f"\n\n{_FILES_HEADER}\n"
# A long turn's older steps, folded inside the turn into one note (TD-5460).
# Not a summary: compaction counts no user turn in it.
FOLD_HEADER = "[Earlier steps of this turn folded]"
# What the model wrote during those steps goes under this line of the note.
FOLD_NOTES = "What you wrote along the way, oldest first:"


def guidance_terms(guidance: str) -> frozenset[str]:
    """Words of four or more letters in *guidance*, lowercased."""
    return frozenset(w.lower() for w in re.findall(r"[A-Za-z0-9_][\w.-]{3,}", guidance))


def summary_header(turns: int, guidance: str = "") -> list[str]:
    """The core's first lines: the turns it stands for, and its guidance."""
    header = [f"{_SUMMARY_HEADER} ({turns} user turn{'' if turns == 1 else 's'})"]
    if guidance:
        header.append(f"Kept in view, as asked: {guidance}")
    return header


def is_summary(message: ChatMessage) -> bool:
    """True when *message* is a compaction summary."""
    return message.role == "system" and content_as_text(message.content).startswith(_SUMMARY_HEADER)


def is_fold(message: ChatMessage) -> bool:
    """True when *message* is the note a long turn's older steps folded into (TD-5460)."""
    return message.role == "system" and content_as_text(message.content).startswith(FOLD_HEADER)


def compose(core: str, carry: str = "", files: str = "", words: Words | None = None) -> str:
    """The summary message: *core*, then the user's *words*, *carry* and *files* if any."""
    text = core + (words.text() if words is not None else "")
    carry = carry.strip()
    if carry:
        text += f"{_CARRY_MARK}{carry}"
    files = files.strip()
    if files:
        text += f"{_FILES_MARK}{files}"
    return text


def user_words(text: str) -> Words:
    """What the summary *text* has of the user's own words (TD-5597)."""
    found = _words_in(text)
    return found[2] if found is not None else Words()


def _words_in(text: str) -> tuple[int, int, Words] | None:
    return find_words(text, (_CARRY_MARK, _FILES_MARK))


def _own_parts(text: str) -> tuple[str, str]:
    """A summary's *text* up to what it carried, and from there on. The user's words may
    hold one of the marks themselves, so they are read past."""
    found = _words_in(text)
    past = found[1] if found is not None else 0
    cuts = [at for at in (text.find(_CARRY_MARK, past), text.find(_FILES_MARK, past)) if at >= 0]
    end = min(cuts) if cuts else len(text)
    return text[:end], text[end:]


def carried(text: str) -> str:
    """What a summary carries as still current."""
    return _own_parts(text)[1].partition(_CARRY_MARK)[2].partition(_FILES_MARK)[0]


def with_carry(text: str, carry: str) -> str:
    """The summary *text* with *carry* in place of what it carried."""
    core, rest = _own_parts(text)
    return compose(core, carry, rest.partition(_FILES_MARK)[2])


def summary_core(text: str) -> str:
    """What a summary says, without the user's words, what it carried and the files."""
    found = _words_in(text)
    return text[: found[0]] if found is not None else _own_parts(text)[0]


def summary_turn_count(text: str) -> int | None:
    """The user turns a summary's header says it stands for, if it says."""
    counted = _SUMMARY_TURNS.match(text)
    return int(counted.group(1)) if counted is not None else None


def _truncate(text: str, limit: int = _SUMMARY_CHARS_PER_MESSAGE) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


# Where one shortened message ends and the next begins.
_NEXT_LINE = re.compile(r"\n(?=(?:User|Done-check|Assistant|Assistant called tools|Tool result): )")

# What goes first when the shortened messages are over their cap.
_TOOL, _SAID, _ON_TOPIC, _OPENING = range(4)


@dataclass
class _Line:
    """One shortened message, and how long it stays."""

    text: str
    worth: int


def _split_core(core: str) -> tuple[str, list[str]]:
    """An earlier summary's core as what a model wrote and the shortened messages.

    What a model wrote keeps the header with the turns it stands for. It is
    empty when no summary was ever written.
    """
    written, _, shortened = core.partition(_SHORTENED_MARK)
    if not shortened:
        return core, []
    # The extract that carried it on put its own header above.
    at = written.find(f"\n{_SUMMARY_HEADER}")
    return written[at + 1 :] if at >= 0 else "", _NEXT_LINE.split(shortened)


def _shorten(message: ChatMessage, on_topic: bool) -> _Line:
    text = content_as_text(message.content)
    limit = _SUMMARY_CHARS_ON_TOPIC if on_topic else _SUMMARY_CHARS_PER_MESSAGE
    if message.tool_calls:
        names = ", ".join(tc.function.name for tc in message.tool_calls if tc.function is not None)
        line = f"Assistant called tools: {names}"
    elif message.role == "assistant":
        line = f"Assistant: {_truncate(text, limit)}"
    elif message.role == "tool":
        line = f"Tool result: {_truncate(text, limit)}"
    else:
        line = f"{'Done-check' if message.check else 'User'}: {_truncate(text, limit)}"
    return _Line(line, _worth(line, on_topic))


def _worth(line: str, on_topic: bool) -> int:
    if on_topic:
        return _ON_TOPIC
    return _TOOL if line.startswith(("Assistant called tools: ", "Tool result: ")) else _SAID


def _said_in_fold(note: str) -> list[str]:
    """What the model wrote in the steps a long turn folded, as its messages."""
    said = note.partition(FOLD_NOTES)[2].partition("\n\n")[0]
    return [f"Assistant: {_truncate(line[2:])}" for line in said.splitlines() if line[:2] == "- "]


def render_extractive(dropped: list[ChatMessage], guidance: str = "", turns: int = 0) -> str:
    """Deterministic extractive summary of the dropped span.

    A summary a model wrote for an earlier compaction can fall inside the
    span. It stays whole, and the messages go under it, shortened (TD-5519):
    this is what stands in when the next summary fails, and one failure must
    not cost what was already summed up.

    Over ``_SUMMARY_MAX_CHARS`` the shortened messages go oldest first: what
    tools were called and answered, then what was said, then what mentions
    the *guidance* (TD-5109), which also keeps up to
    ``_SUMMARY_CHARS_ON_TOPIC`` characters of a message. Those an earlier
    extract shortened go with them, so repeated failures do not pile up.
    While there is no model's summary to say what the work is, the opening
    request stays.

    The header says how many user *turns* the summary stands for, so the
    window's user-turn numbers can be mapped back (TD-5109).
    """
    terms = guidance_terms(guidance)

    def on_topic(text: str) -> bool:
        lowered = text.lower()
        return any(term in lowered for term in terms)

    written: list[str] = []
    lines: list[_Line] = []
    for message in dropped:
        text = content_as_text(message.content)
        if message.role != "system":
            lines.append(_shorten(message, on_topic(text)))
            continue
        # Only a long turn's fold and an earlier summary can land here.
        if is_fold(message):
            shortened = _said_in_fold(text)
        else:
            summary, shortened = _split_core(summary_core(text))
            if summary:
                written.append(summary)
        lines += [_Line(line, _worth(line, on_topic(line))) for line in shortened]
    if not written:
        opening = next((line for line in lines if line.text.startswith("User: ")), None)
        if opening is not None:
            opening.worth = _OPENING

    size = sum(len(line.text) + 1 for line in lines)
    out: set[int] = set()
    # The sort is stable: of those worth the same, the oldest goes first.
    for at in sorted(range(len(lines)), key=lambda at: lines[at].worth):
        if size <= _SUMMARY_MAX_CHARS:
            break
        out.add(at)
        size -= len(lines[at].text) + 1
    kept = [line.text for at, line in enumerate(lines) if at not in out]
    return "\n".join(
        [
            *summary_header(turns, guidance),
            *written,
            *([_SHORTENED_HEADER, *kept] if kept else []),
        ]
    )


def render_model_core(body: str, guidance: str = "", turns: int = 0) -> str:
    """The core around the worker's summary *body* (TD-5128).

    Same header as the extractive core, so the window's turn numbers and
    a later fold read it the same way. A worker can copy the line that marks
    shortened messages from what it was given; there it would hide its summary
    from the next extract, so it goes. So does the line above the user's words.
    """
    body = body.replace(_SHORTENED_HEADER, "").replace(WORDS_HEADER, "").strip()
    return "\n".join([*summary_header(turns, guidance), body])
