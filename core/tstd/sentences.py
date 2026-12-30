"""The sentences of a text in the languages that people write to TST Desk (TD-5607)."""

from __future__ import annotations

from .late import late_re as re

#: The marks that end a sentence. Chinese and Japanese put no space behind theirs.
_WIDE_ENDS = "\u3002\uff01\uff1f\uff61"
ENDS = f".!?\u2026\u061f\u06d4\u0964\u0965{_WIDE_ENDS}"
#: The marks that end a question, in Arabic, Chinese and Japanese too.
ASKS = "?\u061f\uff1f"
#: What may stand behind the mark: the end of a quotation or a bracket.
CLOSES = "\"')\u201d\u00bb\u300d\u300f\uff09"
_SPACE = re.compile(
    rf"(?<=[{ENDS}])[{CLOSES}]*\s+|(?<=[{_WIDE_ENDS}])[{CLOSES}]*(?=[^{ENDS}{CLOSES}\s])"
)
#: What stands before a full stop that ends no sentence: a number ("3. Mai"), one letter, a
#: short title or abbreviation.
_NO_END = re.compile(
    r"(?:\b\d{1,4}|\b[^\W\d_]|\b(?:dr|mr|mrs|ms|st|no|nr|vs|etc|bzw|ca|usw|sr|sra|srta|dra|"
    r"prof|approx|fig|jan|feb|apr|aug|sept?|oct|okt|nov|dec|dez))\.$",
    re.IGNORECASE,
)
_MONTH = re.compile(
    r"(?:jan|feb|m\u00e4r|mar|apr|ma[iy]|jun|jul|aug|sep|o[ck]t|nov|de[cz]|ene|abr|ago|dic)\w*\b",
    re.IGNORECASE,
)
#: After a number and a full stop ("it says 14. Which one?") these begin a new sentence.
_ASKS = re.compile(
    r"[\u00bf\"'(]*(?:which|what|who|when|where|why|how|is|are|do|does|should|shall|can|may|will|"
    r"welche\w*|was|wer|wann|wo|wie|soll\w*|ist|sind|darf|"
    r"qu\u00e9|cu\u00e1l|qui\u00e9n|cu\u00e1ndo|d\u00f3nde|c\u00f3mo)\b",
    re.IGNORECASE,
)


def _open(text: str) -> bool:
    """Whether a quotation, a bracket or a piece of code has begun in *text* and not ended."""
    quotes = ("\u201e", "\u201c") if "\u201e" in text else ("\u201c", "\u201d")
    pairs = (quotes, ("(", ")"), ("\uff08", "\uff09"), ("\u300c", "\u300d"), ("\u300e", "\u300f"))
    return text.count("`") % 2 == 1 or any(
        text.rfind(begin) > text.rfind(end) for begin, end in pairs if begin in text
    )


def sentences(line: str, *, for_card: bool = False) -> list[str]:
    """The sentences of one line, with nothing cut out. In doubt after a number one ends:
    what is cut off there is shown. The card (*for_card*) makes one of them, so for it a number
    ends one only before a question, and nothing does before a small letter ("Inc. before")."""
    found: list[str] = []
    start = 0
    for gap in _SPACE.finditer(line):
        short = _NO_END.search(line[max(0, gap.start() - 12) : gap.start()])
        after = line[gap.end() :]
        if short is not None and not (
            short.group()[0].isdigit()
            and (
                _ASKS.match(after)
                if for_card
                else not after[:1].islower() and not _MONTH.match(after)
            )
        ):
            continue
        if _open(line[: gap.end()]) or (
            after[:1].islower() and (for_card or line[: gap.start()].endswith("\u2026"))
        ):
            continue
        found.append(line[start : gap.end()].strip())
        start = gap.end()
    rest = line[start:].strip()
    return [*found, rest] if rest else found
