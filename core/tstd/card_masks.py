"""What the folder trust card hides, and what it may not (audit of 0.5.11).

The card shows a project file's text before the person trusts it. A value
that looks like a key is masked for display, with a mark naming its length;
the hash is still of the file's bytes. Prose is never hidden:

- a mask covers only a secret's own alphabet (no spaces, no newlines);
- a private key is masked only as a whole BEGIN ... END block whose body
  lines are all base64 of 64 characters or fewer;
- anything else is shown as it is.

A value is masked only if it reads like a secret (``reads_like_secret``).
Trust is refused (no hash; the card says why) for a mask over 200
characters, a key block over 8 KB, a key header with no END, or more than
10 values or 1,000 characters hidden in a file. These rules are the
manager's (TD-5401).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .logging import secret_spans

#: The characters a key- or token-shaped mask may cover.
_SECRET_ALPHABET = re.compile(r"[A-Za-z0-9_\-./+=]+")
_PEM_BLOCK = re.compile(
    r"-----BEGIN (?P<kind>[A-Z0-9 ]*)PRIVATE KEY-----\r?\n"
    r"(?:[A-Za-z0-9+/=]{1,64}\r?\n)+"
    r"-----END (?P=kind)PRIVATE KEY-----"
)
_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")

SPAN_LIMIT = 200
PEM_LIMIT = 8 * 1024
#: Per file, valid key blocks not counted (the manager's rule, TD-5401).
COUNT_LIMIT = 10
TOTAL_LIMIT = 1000

TOO_LONG = (
    "A value in it that looks like a key is over 200 characters: too long to "
    "hide, so trusting the folder does not cover this file."
)
PEM_TOO_LONG = (
    "A private key block in it is over 8 KB, so trusting the folder does not cover this file."
)
NO_END = (
    "It has a private key header with no matching end line, so trusting the "
    "folder does not cover this file."
)


@dataclass(frozen=True)
class CardText:
    text: str
    hidden: int
    refusal: str
    # Where the text shows a value the log redactor would mask, as (start,
    # end) in ``text``: the local card marks it "shown only on this
    # computer" (TD-5401, the manager's condition 2).
    marks: tuple[tuple[int, int], ...] = ()


#: Known provider prefixes: the rest of the value need not be high-entropy.
_PROVIDER_PREFIX = re.compile(
    r"^(?:sk-(?:proj-|ant-|or-v1-)?|sk_live_|sk_test_|rk_live_|rk_test_|github_pat_|gh[pousr]_"
    r"|AKIA|xox[abposr]-|xapp-\d-|AIza|glpat-|hf_|eyJ)"
)
_PART_SPLIT = re.compile(r"[.\-_/+]+")
_VOWEL = re.compile(r"[aeiouyAEIOUY]")


def _is_word(part: str) -> bool:
    return part.isalpha() and len(part) >= 2 and _VOWEL.search(part) is not None


def _word_like(value: str) -> bool:
    """Words joined by ``. - _ / +``: every part a word, or for three parts or
    more, at least 70% of them (approved, TD-5401: one ``v2`` or ``9`` among
    words no longer hides the sentence)."""
    parts = [p for p in _PART_SPLIT.split(value) if p]
    if not parts:
        return False
    words = sum(1 for p in parts if _is_word(p))
    if len(parts) >= 3:
        return words / len(parts) >= 0.7
    return words == len(parts)


def _entropy(value: str) -> float:
    counts: dict[str, int] = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    n = len(value)
    return -sum(c / n * math.log2(c / n) for c in counts.values()) if n else 0.0


def reads_like_secret(value: str) -> bool:
    """The manager's predicate (TD-5401): NOT word-like AND (a known provider
    prefix, OR entropy of 3.5 bits per character or more with a digit).

    Measured: real tokens run 4.6-4.8 bits, English letters about 4.1, so
    entropy alone could not tell dot-joined words from a key.
    """
    prefix = _PROVIDER_PREFIX.match(value)
    rest = value[prefix.end() :] if prefix else value
    if _word_like(rest) or _word_like(value):
        return False
    if prefix is not None:
        return True
    return _entropy(value) >= 3.5 and any(ch.isdigit() for ch in value)


def redact_for_card(text: str) -> CardText:
    """*text* as the trust card shows it, its masks, and why it may not be trusted.

    The card's own redactor (TD-5401): logs keep ``redact_secrets``, which
    over-redacts harmlessly. This one masks only what reads like a secret, so
    docs text such as ``OPENAI_API_KEY=your-key-here`` shows and can be
    trusted, and nothing that reads as instructions is hidden. Its output is
    what the window gets: the outbound scrub holds the card's text out.
    """
    pems = [m.span() for m in _PEM_BLOCK.finditer(text) if _is_der(m.group(0))]
    refusal = ""
    if any(not _inside(m.start(), pems) for m in _PEM_BEGIN.finditer(text)):
        refusal = NO_END
    spans: list[tuple[int, int]] = list(pems)
    for start, end in secret_spans(text):
        if any(s < end and start < e for s, e in pems):
            continue
        if _SECRET_ALPHABET.fullmatch(text, start, end) is None:
            continue  # not a secret's alphabet: shown as it is
        if not reads_like_secret(text[start:end]):
            continue  # reads like words or a placeholder: shown as it is
        spans.append((start, end))
    spans.sort()
    for start, end in spans:
        is_pem = (start, end) in pems
        if not refusal and is_pem and end - start > PEM_LIMIT:
            refusal = PEM_TOO_LONG
        if not refusal and not is_pem and end - start > SPAN_LIMIT:
            refusal = TOO_LONG
    plain = [(s, e) for s, e in spans if (s, e) not in pems]
    total = sum(e - s for s, e in plain)
    if not refusal and (len(plain) > COUNT_LIMIT or total > TOTAL_LIMIT):
        refusal = (
            f"{len(plain)} values that look like keys are hidden in it, {total:,} characters "
            f"in all: more than {COUNT_LIMIT} values or {TOTAL_LIMIT:,} characters is too much "
            "to trust unseen, so trusting the folder does not cover this file."
        )
    shown, segments = _masked_with_map(text, spans)
    marks: list[tuple[int, int]] = []
    for start, end in secret_spans(text):
        for orig, until, at in segments:
            if orig <= start and end <= until:
                marks.append((at + start - orig, at + end - orig))
                break
    return CardText(text=shown, hidden=len(spans), refusal=refusal, marks=tuple(marks))


def _is_der(block: str) -> bool:
    """Whether a key block's body decodes to DER: well-formed, not words in base64's alphabet.

    Review of TD-5401: a body of CamelCase words joined by ``/`` and ``+``
    passed the line rule. A real key decodes to an ASN.1 SEQUENCE (0x30)
    whose stated length is what follows.
    """
    import base64
    import binascii

    body = "".join(block.splitlines()[1:-1])
    try:
        der = base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError):
        return False
    if len(der) < 2 or der[0] != 0x30:
        return False
    first = der[1]
    if first < 0x80:
        return 2 + first == len(der)
    count = first & 0x7F
    if count == 0 or count > 4 or len(der) < 2 + count:
        return False
    length = int.from_bytes(der[2 : 2 + count], "big")
    return 2 + count + length == len(der)


def _inside(at: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= at < end for start, end in spans)


def _masked_with_map(
    text: str, spans: list[tuple[int, int]]
) -> tuple[str, list[tuple[int, int, int]]]:
    """The masked text, and each shown stretch as (start, end) in *text* with where it lands."""
    parts: list[str] = []
    segments: list[tuple[int, int, int]] = []
    at = 0
    out = 0
    for start, end in spans:
        if start < at:
            continue
        segments.append((at, start, out))
        parts.append(text[at:start])
        out += start - at
        mark = f"[hidden: {end - start:,} characters]"
        parts.append(mark)
        out += len(mark)
        at = end
    segments.append((at, len(text), out))
    parts.append(text[at:])
    return "".join(parts), segments


def _masked(text: str, spans: list[tuple[int, int]]) -> str:
    parts: list[str] = []
    at = 0
    for start, end in spans:
        if start < at:
            continue  # overlaps one already masked
        parts.append(text[at:start])
        parts.append(f"[hidden: {end - start:,} characters]")
        at = end
    parts.append(text[at:])
    return "".join(parts)
