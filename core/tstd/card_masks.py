"""What the folder trust card hides, and what it may not (audit of 0.5.11).

The card shows a project file's text before the person trusts it. A value
that looks like a key is masked for display, with a mark naming its length;
the hash is still of the file's bytes. Prose is never hidden:

- a mask covers only a secret's own alphabet (no spaces, no newlines);
- a private key is masked only as a whole BEGIN ... END block whose body
  lines are all base64 of 64 characters or fewer;
- anything else is shown as it is.

Trust is refused (no hash; the card says why) for a mask over 200
characters, a key block over 8 KB, a key header with no END, or text the
window would still receive altered, since every frame is redacted on the
way out. These rules are the manager's (TD-5401).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .logging import redact_secrets, secret_spans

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
UNSHOWABLE = (
    "Part of it cannot be shown here as it is, so trusting the folder does not cover this file."
)


@dataclass(frozen=True)
class CardText:
    text: str
    hidden: int
    refusal: str


def card_text(text: str) -> CardText:
    """*text* as the card shows it, how many values it masks, and why it may not be trusted."""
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
    shown = _masked(text, spans)
    # The window gets every frame redacted again; if that would change the
    # card's text, the person would see less than the card claims.
    if not refusal and redact_secrets(shown) != shown:
        refusal = UNSHOWABLE
    return CardText(text=shown, hidden=len(spans), refusal=refusal)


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
