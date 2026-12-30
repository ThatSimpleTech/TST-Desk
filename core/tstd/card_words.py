"""The one sentence of the card, made of what the agent wrote (TD-5607, TD-5612).

The card must never say the opposite of the agent. "The page works on the desktop \u2014 but the
form on the phone sends nothing" stood there up to the dash, and "The table is done. The totals
are still wrong." up to the first full stop. So a sentence stays whole, and what an agent wrote
in several becomes one, with semicolons, as far as it fits. Where something is left out stands
"\u2026"; the tap on the title shows all of it.
"""

from __future__ import annotations

from collections.abc import Sequence

from .goal_end import is_form
from .late import late_re as re
from .named_secrets import without_named_secrets
from .sentences import ASKS, CLOSES, ENDS, sentences

#: About so many letters of several sentences stand on the card. One alone is never cut.
ONE_LINE_CHARS = 160

_WIDE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef\u3000-\u303f]")
_ARABIC = re.compile(r"[\u0600-\u06ff]")
_HINDI = re.compile(r"[\u0900-\u097f]")
_LAST_ENDS = re.compile(rf"[{ENDS}]+(?=[{CLOSES}]*\Z)")
#: A file name, "3a" and "iPhone" stay as they are.
_A_NAME = re.compile(r"\S*(?:[./\\_]\w|\d|\w[A-Z])")
#: Words that have a capital only because a sentence begins with them. No name is here, nor is
#: the polite "Sie" of German; "May" and "Will" count before "I", "you" or "the" alone.
_PLAIN_WORDS = re.compile(
    r"""(?:
    which|what|who|whose|when|where|why|how|is|are|was|were|do|does|did|has|have|had|should|
    shall|can|could|would|must|the|an|it|its|this|that|these|those|there|then|you|your|we|our|
    they|their|he|she|his|her|my|if|and|but|or|so|as|at|in|on|for|from|with|without|please|only|
    all|no|not|nothing|some|one|two|both|after|before|until|while|also|still|just|because|
    everything|every|each|another|now|to|by|of|here|send|put|tell|write|open|choose|pick|check|say|
    a(?=\ (?!is\b|was\b|and\b|or\b)[a-z])|(?:may|will)(?=\ (?:i|you|we|the|it|this|that)\b)|
    qu\u00e9|cu\u00e1l(?:es)?|qui\u00e9n(?:es)?|cu\u00e1ndo|d\u00f3nde|c\u00f3mo|el|la|los|las|una?|es|son|
    est\u00e1n?|hay|faltan?|s\u00ed|por|para|con|sin|y|pero|o|si|puedes?|quieres?|debo|debe|
    welche[rsnm]?|was|wer|wann|wo|wie|soll(?:en)?|ist|sind|darf|der|die|das|den|dem|des|eine?[nmr]?|
    es|er|wir|ich|und|aber|oder|wenn|im|am|auf|f\u00fcr|mit|ohne|von|zu|nur|noch|bitte|keine?|alles|
    schick(?:en)?|gib|sag|schreib
    )\b""",
    re.IGNORECASE | re.VERBOSE,
)


def one_sentence(words: str | None) -> str:
    """What the agent wrote as the one sentence of the card, "" for a form sent back.

    Nothing of it is dropped as far as it fits. Else the first sentence stands there with those
    that fit beside it, or the first that asks, which the person has to answer.
    """
    text = without_named_secrets(words or "").replace("`", "").replace("**", "")
    text = " ".join(text.split())
    if not text or is_form(text):
        return ""
    found = sentences(text, for_card=True)
    begin, end = 0, len(found)
    if end > 1 and len(_joined(found)) > ONE_LINE_CHARS:
        begin = next((at for at, said in enumerate(found) if _asks(said)), 0)
        end = begin + 1
        while begin and _fits(found[begin - 1 : end]):
            begin -= 1
        while end < len(found) and _fits(found[begin : end + 1]):
            end += 1
    line = _joined(found[begin:end])
    if end < len(found):
        whole = _asks(line) or line[-1:] in tuple(CLOSES)
        line = f"{line} \u2026" if whole else f"{_bare(line)}\u2026"
    if begin:
        line = f"\u2026 {line}"
    elif not _A_NAME.match(line):
        line = line[:1].upper() + line[1:]
    return line if _ended(line) else line + _full_stop(line)


def _fits(found: Sequence[str]) -> bool:
    return len(_joined(found)) <= ONE_LINE_CHARS


def _asks(said: str) -> bool:
    return said.rstrip(CLOSES)[-1:] in tuple(ASKS)


def _ended(line: str) -> bool:
    return line.rstrip(CLOSES + "\u201c")[-1:] in ("", *ENDS)


def _bare(said: str) -> str:
    """*said* without the mark at its end. That of a quotation inside it stays."""
    return said if said[-1:] in tuple(CLOSES) else _LAST_ENDS.sub("", said)


def _joined(found: Sequence[str]) -> str:
    """*found* as one sentence. What follows the last question goes into brackets: behind a
    semicolon it would no longer read as one."""
    if len(found) < 2:
        return "".join(found)
    asks = max((at for at, said in enumerate(found) if _asks(said)), default=len(found) - 1)
    *before, last = found[: asks + 1]
    after = found[asks + 1 :]
    text = "".join(found)
    wide = _WIDE.search(text) is not None
    mark = "\uff1b" if wide else "\u061b " if _ARABIC.search(text) else "; "
    parts = [said if said.startswith("\u00bf") else _bare(said) for said in before]
    line = mark.join([*parts[:1], *map(_small, [*parts[1:], last] if parts else [])]) or last
    if not after:
        return line
    behind = _joined(after)
    behind = behind if _ended(behind) else behind + _full_stop(behind)
    return f"{line}\uff08{behind}\uff09" if wide else f"{line} ({behind})"


def _small(said: str) -> str:
    """*said* as it goes on behind a semicolon."""
    at = 1 if said[:1] in ("\u00bf", "\u00a1") else 0
    if _PLAIN_WORDS.match(said, at):
        return said[:at] + said[at : at + 1].lower() + said[at + 1 :]
    return said


def _full_stop(line: str) -> str:
    end = line.rstrip(CLOSES)[-1:]
    return "\u3002" if _WIDE.match(end) else "\u0964" if _HINDI.match(end) else "."
