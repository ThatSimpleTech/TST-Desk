"""The part of a reply the follow-through detector reads (TD-5428).

Only the model's own prose counts. Code blocks, block quotes, tables, text
in quotes or inline code, and drafted messages are someone else's words, or
words for someone else, and are dropped before any rule looks.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_FENCE = re.compile(r"(```|~~~).*?(?:\1|\Z)", re.DOTALL)
#: Quoted text and inline code. A single quote opens and closes only at a
#: word's edge, so an apostrophe ("I'll", "users'") is not a quotation.
_QUOTATIONS = tuple(
    re.compile(pattern)
    for pattern in (
        r"`[^`\n]*`",
        r"\"[^\"]*\"",
        r"\u201c[^\u201d]*\u201d",
        r"«[^»]*»",
        r"\u2018(?:[^\u2018\u2019]|\u2019(?=\w))*\u2019(?!\w)",
        r"(?<!\w)'(?=\S)(?:[^'\n]|'(?=\w))*?(?<=\S)'(?!\w)",
    )
)

# ── Drafted messages ────────────────────────────────────────────────────
# Matched on a line with markdown emphasis and heading marks removed.

#: A line that opens a message and is part of it.
_DRAFT_HEAD = re.compile(
    r"^(?:(?:subject|asunto)\s*:.*"
    r"|(?:hi|hello|hey|dear|hola|estimad[oa]s?|querid[oa]s?|buen[oa]s (?:d[ií]as|tardes|noches))"
    r"(?:\s+[^\s,!?:]+){0,4}\s*[,:])$"
)
#: A line that introduces a message: the message starts under it.
_DRAFT_LEAD = re.compile(
    r"(?:\b(?:draft|borrador)\b"
    r"|\b(?:here(?:'s| is)|aqu[ií] (?:tienes|est[aá]|va))\b.*"
    r"\b(?:e-?mail|reply|response|(?<!error )(?<!commit )message|note|text"
    r"|correo|mensaje|respuesta|nota)\b"
    r"|\b(?:you (?:can|could|might) send|puedes (?:enviar|mandar)(?:le)?)\b)"
    r".*:$"
)
_SIGN_OFF = re.compile(
    r"^(?:(?:best|kind|warm)(?: regards| wishes)?|regards|many thanks|thanks(?: so much| again)?"
    r"|thank you|cheers|sincerely|warmly|saludos(?: cordiales)?|un (?:cordial )?saludo"
    r"|un abrazo|atentamente|gracias)\s*,?$"
)
_RULE = re.compile(r"^(?:-{3,}|\*{3,}|_{3,})$")

# ── Paragraphs and sentences ────────────────────────────────────────────

_LIST_ITEM = re.compile(r"^\s*(?:[-*+•]|\d{1,3}[.)])\s+")
_SENTENCE_END = re.compile(r"(?<=[.!?\u2026])[\"')\]]*\s+|\n+")
# "This will take a moment." after the announcement does not take it back.
_FILLER = re.compile(
    r"^(?:this (?:will|may|might|could) take|this takes|hang tight|one moment|stand by"
    r"|bear with me|give me a (?:moment|second|minute|sec)|just a (?:moment|second)"
    r"|un momento|esto (?:tardar[aá]|llevar[aá]|puede tardar))\b"
)


def prose_paragraphs(text: str) -> list[list[str]]:
    """The reply's own paragraphs, each as folded sentences, in order.

    A list under a lead-in line is left out: the lead-in says what it is.
    A reply that ends inside a drafted message gives nothing at all, since
    the line that introduced the draft was delivered with it.
    """
    body = _FENCE.sub("\n\n", text)
    for pattern in _QUOTATIONS:
        body = pattern.sub(_stand_in, body)
    lines = _without_drafts(_fold(body).split("\n"))
    if lines is None:
        return []
    paragraphs: list[list[str]] = []
    previous: list[str] = []
    for block in re.split(r"\n\s*\n", "\n".join(lines)):
        if block.startswith(("    ", "\t")) and not _LIST_ITEM.match(block):
            continue
        kept = [line.strip() for line in block.split("\n")]
        # A heading labels a section; it is not a sentence of the reply.
        kept = [line for line in kept if line and not line.startswith((">", "|", "#"))]
        if not kept:
            continue
        # A list standing apart from the line that introduces it.
        listed = all(_LIST_ITEM.match(line) for line in kept)
        if listed and previous and previous[-1].endswith(":"):
            continue
        previous = kept
        sentences = _sentences(_without_list(kept))
        while sentences and _FILLER.match(sentences[-1]):
            sentences.pop()
        if sentences:
            paragraphs.append(sentences)
    return paragraphs


def _stand_in(match: re.Match[str]) -> str:
    """A placeholder that keeps the sentence's shape, and its end."""
    inner = match.group(0)[1:-1].rstrip()
    return "x." if inner.endswith((".", "!", "?")) else "x"


def _fold(text: str) -> str:
    """Lower case, straight apostrophes, no markdown emphasis."""
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    # A "* " bullet stays, for the list rules.
    return re.sub(r"\*\*|__|\*(?=\w)|(?<=[\w.!?:,])\*", "", text).casefold()


def _without_drafts(lines: Sequence[str]) -> list[str] | None:
    """*lines* minus any drafted message, or ``None`` if the reply ends in one."""
    if _ends_signed(lines):
        return None
    kept: list[str] = []
    drafting = signed = False
    for line in lines:
        bare = line.strip().lstrip("# ").strip()
        if not drafting:
            if _DRAFT_HEAD.match(bare):
                drafting, signed = True, False
                continue
            kept.append(line)
            if _DRAFT_LEAD.search(bare):
                drafting, signed = True, False
        elif _RULE.match(bare) or (signed and not bare):
            drafting = False
            kept.append("")
        elif _SIGN_OFF.match(bare):
            signed = True
    return None if drafting else kept


def _ends_signed(lines: Sequence[str]) -> bool:
    """Whether the reply closes like a letter: "Best," and at most a name."""
    filled = [line.strip() for line in lines if line.strip()]
    for back, line in enumerate(reversed(filled[-3:])):
        if line.endswith(",") and _SIGN_OFF.match(line):
            return all(len(after.split()) <= 4 for after in filled[len(filled) - back :])
    return False


def _without_list(lines: list[str]) -> list[str]:
    """Drop a closing list under a lead-in line in the same paragraph."""
    end = len(lines)
    while end > 0 and _LIST_ITEM.match(lines[end - 1]):
        end -= 1
    if 0 < end < len(lines) and lines[end - 1].endswith(":"):
        return lines[:end]
    return [_LIST_ITEM.sub("", line) for line in lines]


def _sentences(lines: Sequence[str]) -> list[str]:
    joined = "\n".join(lines)
    return [part.strip() for part in _SENTENCE_END.split(joined) if re.search(r"\w", part)]
