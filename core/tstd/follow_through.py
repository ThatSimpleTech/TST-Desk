"""Does a finished reply say the work is still going? (TD-5428)

A model can end its turn on "Next I'll extract the open actions" and call
no tool. :func:`announced_next_step` finds such a reply, in English and
Spanish, from the reply's text alone. The loop only asks it about a reply
that made no tool call.

Two ways to match, both read from the end of the reply:

- a short phrase list, in the last two sentences of the last paragraph;
- the last sentence is first person and future tense ("I'll check the
  logs.", "Revisaré los registros.").

Offers, sign-offs, questions and anything that waits for the person never
match. When in doubt it does not match: a missed announcement ends the
turn as before, while a false match sends a finished model back to work.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

#: Phrases that announce a next step, as they read after :func:`_fold`.
PHRASES: tuple[str, ...] = (
    # English
    "next i'll",
    "next, i'll",
    "next i will",
    "next, i will",
    "next i'm going to",
    "next, i'm going to",
    "now i'll",
    "now i will",
    "now i'm going to",
    "i'll now",
    "i will now",
    "i'm now going to",
    "let me now",
    "let me next",
    "i'm still working",
    "i am still working",
    "i'm still going",
    "i'll continue",
    "i will continue",
    "i'll keep going",
    "i'll proceed",
    "moving on to",
    # Spanish
    "ahora voy a",
    "ahora, voy a",
    "a continuación voy a",
    "a continuación, voy a",
    "ahora procedo a",
    "voy a continuar",
    "voy a seguir",
    "sigo trabajando",
    "sigo en ello",
    "continúo con",
    "continuaré",
    "seguiré con",
    "déjame ahora",
    "ahora déjame",
    "todavía estoy trabajando",
    "aún estoy trabajando",
)

#: The reply hands the turn back to the person: nothing before it counts.
_HAND_BACK = re.compile(
    r"\blet me know\b|\btell me\b|\bjust say\b|\bsay the word\b|\bup to you\b"
    r"|\bi(?:'ll| will| am going to|'m going to) wait\b"
    r"|\b(?:i'm|i am|i'll be|still) waiting\b|^waiting (?:for|on)\b"
    r"|\byour (?:answer|reply|response|confirmation|approval|go-ahead|decision|call)\b"
    r"|\b(?:once|when|after|as soon as|until) you(?:'re|'ve)?\b"
    r"(?! (?:asked|wanted|had|mentioned|described|listed|sent me))"
    r"|\bif you(?:'d|'re)?\b|\bshould you\b|\bwould you\b|\bshall i\b"
    r"|\bav[ií]same\b|\bdime\b|\bdecime\b|\bconf[ií]rma(?:me|lo)\b|\bind[ií]came\b"
    r"|\bsi (?:quieres|lo deseas|deseas|necesitas|prefieres|te parece|me)\b"
    r"|\bcuando (?:me|quieras|puedas|tengas|confirmes)\b|\ben cuanto (?:me|tengas|confirmes)\b"
    r"|\b(?:espero|esperar[eé]|esperando) (?:tu|su|a que|la|el)\b|\ba la espera\b"
    r"|\bt[uú] (?:respuesta|confirmaci[oó]n|visto bueno)\b"
)

#: A sentence that only offers, signs off or sets a standing habit.
_NOT_A_STEP = re.compile(
    # A condition that opens the sentence, or an offer's tail. "I'll check if
    # it builds" is a step.
    r"^(?:if|si)\b|[,;(]\s*if (?:that|so|needed|necessary|anything|there|it)\b"
    r"|\bif (?:needed|necessary|that (?:helps|works|would help)|anything (?:else|changes))\b"
    r"|\bunless\b|\bwhenever\b"
    r"|\bin case you\b|\bhappy to\b|\bglad to\b|\bfeel free\b|\bbe here\b|\baround if\b"
    r"|\bi(?:'ll| will) (?:also |always |still )?be (?:here|around|ready|waiting|available"
    r"|happy|glad)\b"
    r"|\bi(?:'ll| will) let you\b|\bthat(?:'s| is) (?:all|everything|it)\b|\beso es todo\b"
    # Delivered in the same breath: "Let me summarize: ..." is the summary.
    r"|\blet me (?:summari[sz]e|explain|clarify|recap|walk you through|break|be)\b"
    r"|\bd[eé]jame (?:resumir|explicar|aclarar)"
    r"|\blet you know\b|\bkeep (?:that|this|it) in mind\b"
    r"|\b(?:stop|leave it|end it|pause|hold off) (?:there|here|for now)\b"
    r"|\bi(?:'ll| will) (?:remember|stop|pause|hold|leave|say|admit|note|add that|be honest"
    r"|wrap (?:this |it )?up)\b"
    r"|\bfrom now on\b|\bgoing forward\b|\bin (?:the )?future\b|\bfrom here on\b|\bnext time\b"
    r"|\bi(?:'ll| will| am|'m)? (?:not|never|no longer)\b|\bi won't\b"
    r"|\baqu[ií] estar[eé]\b|\bestar[eé] (?:aqu[ií]|atent[oa]|pendiente|disponible)\b"
    r"|\bestoy (?:aqu[ií]|a (?:tu|su) disposici[oó]n)\b|\bquedo (?:atent[oa]|pendiente)\b"
    r"|\bte (?:aviso|avisar[eé]|digo|dir[eé]|cuento|contar[eé])\b|\bcon gusto\b|\bencantad[oa]\b"
    r"|\b(?:lo )?tendr[eé] en cuenta\b|\brecordar[eé]\b|\bsi (?:hace falta|es necesario)\b"
    r"|\bde ahora en adelante\b|\ba partir de ahora\b|\ben el futuro\b|\bla pr[oó]xima vez\b"
    r"|\bno (?:voy a|vamos a|continuar[eé]|seguir[eé])\b|\blo dejo (?:aqu[ií]|as[ií])\b"
)

# Where a clause may start, so "everything I'll need" is not an announcement.
_CLAUSE = (
    r"(?:^|[,;:.!\u2014\u2013(]\s*|\s-\s+|"
    r"\b(?:and|so|then|now|next|first|finally|okay|ok|y|luego|ahora|primero|despu[eé]s)\s+)"
)
_ENGLISH_FUTURE = re.compile(
    _CLAUSE + r"(i'll|i will|i shall|i'm going to|i am going to|i'm about to|i am about to|"
    r"let me)\s+(?:(?:also|then|now|just|next)\s+)?[a-z]+"
)
# "After the build I'll run the tests": a time lead lets the marker sit anywhere.
_ENGLISH_LEAD = re.compile(
    r"^(?:next|now|then|first|after|once|finally)\b.*?\b(i'll|i will|i'm going to)\s+[a-z]+"
)
_SPANISH_GOING = re.compile(
    _CLAUSE + r"(voy a(?! ser\b)|vamos a(?! ser\b)|procedo a|paso a|d[eé]jame|perm[ií]teme)\s+\w+"
)
# The simple future, first person singular: -aré, -eré, -iré and the irregulars.
_SPANISH_FUTURE = re.compile(r"\b(\w{2,}(?:ar|er|ir)é|har[eé]|pondr[eé]|compondr[eé])(?!\w)")
_NOT_VERBS = frozenset({"seré", "estaré", "querré", "esperaré", "avisaré", "quedaré"})

# "This will take a moment." after the announcement does not take it back.
_FILLER = re.compile(
    r"^(?:this (?:will|may|might|could) take|this takes|hang tight|one moment|stand by"
    r"|bear with me|just a (?:moment|second)|un momento|esto (?:tardar[aá]|llevar[aá]"
    r"|puede tardar))\b"
)
_CODE_BLOCK = re.compile(r"(```|~~~).*?(?:\1|\Z)", re.DOTALL)
_QUOTED = re.compile(r"\"[^\"\n]*\"|\u201c[^\u201d\n]*\u201d|«[^»\n]*»")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+\u2022]|\d{1,3}[.)])\s+")
_SENTENCE_END = re.compile(r"(?<=[.!?\u2026])[\"')\]]*\s+|\n+")
#: Closing paragraph sentences the phrase list reads.
_PHRASE_WINDOW = 2


def announced_next_step(text: str) -> str | None:
    """The phrase that says *text* will go on working, or ``None``.

    The returned value is the list's phrase, or the future-tense marker
    ("i'll", "voy a", "revisaré"), never a longer piece of the reply.
    """
    sentences = _closing_sentences(text)
    if not sentences:
        return None
    last = sentences[-1]
    if _is_question(last) or _HAND_BACK.search(last):
        return None
    for sentence in reversed(sentences[-_PHRASE_WINDOW:]):
        if _excluded(sentence):
            continue
        for phrase in PHRASES:
            if re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", sentence):
                return phrase
    return None if _excluded(last) else _future_marker(last)


def _future_marker(sentence: str) -> str | None:
    for pattern in (_ENGLISH_FUTURE, _ENGLISH_LEAD, _SPANISH_GOING):
        match = pattern.search(sentence)
        if match:
            return match.group(1)
    for match in _SPANISH_FUTURE.finditer(sentence):
        if match.group(1) not in _NOT_VERBS:
            return match.group(1)
    return None


def _excluded(sentence: str) -> bool:
    return bool(
        _is_question(sentence) or _HAND_BACK.search(sentence) or _NOT_A_STEP.search(sentence)
    )


def _is_question(sentence: str) -> bool:
    return sentence.rstrip(" \"')]*_").endswith("?") or sentence.startswith("¿")


def _fold(text: str) -> str:
    """Lower case, straight apostrophes, no markdown emphasis."""
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"[*`]|__", "", text).casefold()


def _closing_sentences(text: str) -> list[str]:
    """The sentences of the reply's last paragraph, folded.

    Code and quoted speech are someone else's words and are dropped. A
    list at the end keeps the line that introduces it.
    """
    body = _QUOTED.sub(" ", _CODE_BLOCK.sub("\n\n", text))
    paragraphs: list[list[str]] = []
    for block in re.split(r"\n\s*\n", _fold(body)):
        lines = [line.strip() for line in block.splitlines()]
        kept = [line for line in lines if line and not line.startswith((">", "|"))]
        if kept:
            paragraphs.append(kept)
    while paragraphs:
        closing = paragraphs.pop()
        while paragraphs and _LIST_ITEM.match(closing[0]) and _opens_list(paragraphs[-1]):
            closing = paragraphs.pop() + closing
        sentences = _sentences(_without_list(closing))
        while sentences and _FILLER.match(sentences[-1]):
            sentences.pop()
        if sentences:
            return sentences
    return []


def _opens_list(paragraph: Sequence[str]) -> bool:
    return paragraph[-1].endswith(":") or bool(_LIST_ITEM.match(paragraph[0]))


def _without_list(lines: list[str]) -> list[str]:
    """Drop a closing list under a lead-in line: the lead-in says what it is."""
    end = len(lines)
    while end > 0 and _LIST_ITEM.match(lines[end - 1]):
        end -= 1
    if 0 < end < len(lines) and lines[end - 1].endswith(":"):
        return lines[:end]
    return [_LIST_ITEM.sub("", line) for line in lines]


def _sentences(lines: Sequence[str]) -> list[str]:
    joined = "\n".join(line.lstrip("# ") for line in lines)
    return [part.strip() for part in _SENTENCE_END.split(joined) if re.search(r"\w", part)]
