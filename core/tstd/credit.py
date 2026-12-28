"""When a refused call means the account has nothing left to pay with.

Most providers answer an empty account with HTTP 402. Others send a 400, a
403 or a 429 and say it only in the error's code, type or sentence. Read as
the status alone, that is a bad request, a missing permission or a rate limit
worth waiting for, and the turn ends there although a backup stands by
(fallback.py).

What has to be said is that this account's balance, credits or quota are
gone. A sentence has one of four shapes for that: "exhausted your credits",
"your credits are exhausted", "you have no credits", "this request needs more
credits". Advice, the accounts of others, a permission, a tool or a field can
name credit too, and a complaint about the request can quote such a sentence
from the chat; a refusal about anything else keeps the code of its status.

A quota by the minute is no empty account either. It is back in a moment, so
it is waited out like any rate limit.
"""

from __future__ import annotations

from collections.abc import Iterator

from .late import late_re as re
from .refusal_words import own_words

INSUFFICIENT_CREDITS = "insufficient_credits"
QUOTA_EXHAUSTED = "quota_exhausted"
RATE_LIMITED = "rate_limited"

#: The codes of a call refused because the account is spent.
CREDIT_CODES = frozenset({INSUFFICIENT_CREDITS, QUOTA_EXHAUSTED})

#: The statuses a provider hides it under. A 402 needs no reading.
_SAYS_IT_IN_WORDS = frozenset({400, 403, 429})

# ── what a message says about this account ────────────────────────────────

_SENTENCE_END = re.compile(r"(?<=[.!?;])\s+|\n")
#: The address of a billing page is no statement about the bill.
_LINK = re.compile(r"\b(?:https?://|www\.)\S*[^\s.,;:!?)\]}'\"]")
#: "If you need more credits, ...", "once the quota is spent, ...". "When
#: calling the model" tells where it happened, not under what condition. And
#: "refused until your balance is positive" and "after the last request your
#: balance dropped" tell how things stand.
_CONDITION = re.compile(
    r"\b(?:if|when(?:ever)?|once|unless|whether|in\s+case|should\s+you|"
    r"until(?!(?:\s+[\w']+){1,6}\s+positive\b)|after(?=(?:\s+[\w']+){1,6}\s+resets?\b))\b"
    r"(?!\s+\w+ing\b)[^,:]*[,:]?|^to\s[^,]*,",
    re.I,
)
#: "Accounts with no credits get 5 a minute" is about others. "Users in your
#: organization" is not, nor is "an account with no credits cannot call this".
_MANY = r"(?:accounts|users|customers|organi[sz]ations|teams|members|subscribers|plans|tiers)"
_SHUT_OUT = r"cannot\s+(?:call|use|access)\b"
_OTHERS = re.compile(
    rf"\b(?:your|these|our)\s+(?:\w+\s+)?{_MANY}\b|\b{_MANY}\s+(?:in|of|on)\s+(?:your|this)\b|("
    rf"\b(?:{_MANY}|(?:an?|any|each|every)\s+(?:\w+\s+)?(?:account|user|customer|team|plan|tier))\b"
    rf"(?!\s+(?:balance|credits?|quota|funds)\b|\s+with\s+no\s+\w+\s+{_SHUT_OUT}).*)",
    re.I,
)

#: A quoted text. A mark inside a word is an apostrophe, and one that never
#: closes quotes all that follows.
_QUOTED = re.compile(
    "|".join(rf"(?<!\w){mark}(?:[^{mark}\\]+|\\.|{mark}(?=\w))*{mark}?" for mark in "'\"`")
    + "|\u201c[^\u201d]*\u201d?",
    re.S,
)
#: What a complaint about the request is about, and how it says so.
_PART = re.compile(r"\b(?:values?|names?|prompts?|content|arguments?)\b", re.I)
_FAULT = re.compile(
    r"\b(?:invalid|malformed|unsupported|unexpected|not\s+(?:allowed|valid|supported|permitted)|"
    r"may\s+not|must|cannot\s+(?:be|contain)|pars(?:e|ed|ing)|block(?:s|ed)|flagged)\b",
    re.I,
)


def _unquoted(message: str) -> str:
    """*message* without its quotes, if it complains about what it quotes.

    "The text 'You have no credits left' is not allowed" repeats the chat's
    own words. A gateway that quotes the provider's refusal complains about
    no value, name, prompt, content or argument, and keeps the quote.
    """
    around = _QUOTED.sub(" it ", message)
    return around if _PART.search(around) and _FAULT.search(around) else message


def _stated(message: str) -> list[str]:
    """What *message* says about this account, sentence by sentence.

    Questions, conditions, links and what holds for other accounts go: a rate
    limit often advises on credit without saying that this account has none.
    """
    kept = []
    for sentence in _SENTENCE_END.split(_LINK.sub(" ", message)):
        if not sentence.rstrip().endswith("?"):
            sentence = _CONDITION.sub(" ", sentence)
            kept.append(_OTHERS.sub(lambda m: "" if m[1] else m[0], sentence))
    return kept


# ── that the account is empty ────────────────────────────────────────────

_MONEY = r"(?:balances?|credits?|funds)"
_QUOTA = r"quotas?"
# The word has to be what the sentence is about: "no credits scope", "the
# balance tool" and "a credit card" are about something else. So only the end
# or a small word may follow it.
_HEAD = (
    r"(?=\s*(?:$|[^\w\s](?!\w))|\s+(?:and|or|but|for|to|on|in|at|of|with|by|from|via|per|than|as|"
    r"so|because|during|under|is|are|was|were|has|have|had|left|remain(?:s|ing)?|available|"
    r"limits?|allowance|"
    r"error|exception|please|now|yet|today|right|any\s?more|you|your|this|that)\b)"
)
# What can stand before it: "insufficient account balance", "all of your free
# credits". After "your" a name may too: "your Acme Pro credits".
_WORDS = (
    r"(?:(?:(?:your|its|their|our|my)\s+(?:(?!(?:of|for|on|in|to|and|or|limits?)\b)[\w.,'-]+\s+){0,3}?|"
    r"(?:of|the|any|all|end|more|up|this|current|currently|available|remaining|entire|total|account|"
    r"whole|wallet|prepaid|prepayment|pre|paid|api|token|usage|call|volume|included|credit|usd|free|"
    r"daily|weekly|monthly|organi[sz]ation|team|user|project|workspace|key)(?:'?s)?\s+)){0,4}"
)
_BE = (
    r"(?:is|are|was|were|has|have|had|been|be|already|now|currently|fully|completely|all|also|at|"
    r"(?:fallen|dropped)(?:\s+to)?)"
)
_ZERO = r"(?:usd\s?)?[$\u20ac\u00a3\u00a5]?\s?0(?:[.,]0+)?(?![.,]?\d)"
_BELOW_ZERO = r"(?:-\s?[$\u20ac\u00a3\u00a5]?|[$\u20ac\u00a3\u00a5]\s?-)\s?\d"
_NONE = rf"(?:no|zero|{_ZERO})"
_GONE = r"(?:exhausted|depleted|expired|overdrawn|overdue|negative|empty|insufficient|low)"
# "exhausted your credits"
_LACKS = (
    rf"(?<!\bno\s)(?<!\bnot\s)(?:{_GONE}|exceed(?:s|ed|ing)?|too\s+few|"
    r"not\s+(?:enough|sufficient)|(?<!\d\s)out\s+of|"
    r"(?:(?:not|no\s+longer)\s+(?:have|has)|lack(?:s|ing)?)"
    r"(?:\s+(?:any|enough|(?:a\s+)?sufficient))?|"
    r"(?:hit|reached|consumed|spent|used|over)(?=\s+(?:up|all|the|your|its|their|our|quota|100))"
    r"(?:\s+100\s?%)?)"
)
# "your credits are exhausted", "the balance of your account is too low"; "used"
# only as "all used" or "fully used"
_ARE_GONE = (
    rf"(?:too\s+low|not\s+(?:enough|sufficient)|{_GONE}|spent|consumed|used\s+up|(?<=[ly]\s)used|"
    r"r[ua]n\s+out|gone|zero|below|(?:do(?:es)?\s+not|cannot)\s+cover|"
    r"(?:lower|less)\s+than\s+the\s+cost|"
    r"(?:exceeded|reached|hit|over)(?=\s*(?:$|[^\w\s])|\s+(?:for|on|in|at|by|and|or|please)\b))"
)
_TAIL = rf"(?:\s+(?:of|for|in|on)(?:\s+(?!(?:{_BE}|not|must|may|can|will)\b)[\w']+){{1,4}})?"
_OF_THIS_ACCOUNT = (
    r"(?=\s*$|\s+(?:left|remaining|available|on)\b|"
    r"\s+in\s+(?:your|this|the)\s+(?:\w+\s+)?(?:account|wallet|organi[sz]ation|team|project|workspace)\b)"
)
# "you need more credits to continue", not "... for a higher limit" or "... than
# the limit of this key"
_NEEDED = r"(?:more|additional|a\s+(?:positive|sufficient|higher|larger))"
_TO_GO_ON = (
    r"(?=\s*(?:$|[^\w\s])|\s+(?:or|than(?!(?:\s+[\w']+){1,3}\s+limit\b)|"
    r"to\s+(?:continue|proceed|use|make|run|send|complete|process|perform|access|call))\b)"
)


def _says(what: str) -> re.Pattern[str]:
    """The four shapes in which a sentence says that *what* is gone."""
    phrase = rf"{_WORDS}{what}"
    be = rf"(?:\s+{_BE}\b)"
    return re.compile(
        rf"""
        # exhausted your credits
        \b{_LACKS}\s+{phrase}{_HEAD} |
        # your credits are exhausted, the balance of your account is $0.00
        \b{what}(?:\s+(?:limits?|allowance))?{_TAIL}{be}{{0,4}}(?:\s+|\s*[:=]\s*){_ARE_GONE}\b |
        \b{what}(?:\s+of\s+|{_TAIL}(?:\s*[:=]\s*|{be}{{1,4}}\s+))(?:{_ZERO}|{_BELOW_ZERO}) |
        # you have no credits, there are 0 credits left
        \b(?:have|has|had)\s+(?:{_BE}\s+)?{_NONE}\s+{phrase}{_HEAD} |
        \bthere\s+(?:is|are)\s+{_NONE}\s+{phrase}{_OF_THIS_ACCOUNT} |
        (?<![\w.]){_NONE}\s+{phrase}\s+(?:is\s+|are\s+)?(?:left|remain(?:s|ing)?|available)\b |
        ^\s*{_NONE}\s+{phrase}\s*[.!]?$ |
        # the three below say it in passing
        \bfree\s+(?:\w+\s+)?{what}\s+(?:has|have)\s+been\s+used\b |
        \buntil\s+{phrase}\s+(?:is|are)\s+positive\b |
        \bwith\s+{_NONE}\s+{phrase}\s+{_SHUT_OUT} |
        # this request needs more credits
        (?:^\s*|\b(?:(?:this|the|your)\s+\w+|you|it)\s+(?:(?:will|would|still)\s+)?)
        (?:needs?|requires?|must\s+have)\s+{_NEEDED}\s+{phrase}{_TO_GO_ON}
        """,
        re.X,
    )


_NO_MONEY = _says(_MONEY)
_NO_QUOTA = _says(_QUOTA)
# Said without either word: an unpaid account, and a spending limit that was
# reached. The Chinese is "balance insufficient", as those providers send it.
_UNPAID = re.compile(r"\barrearage\b|余额不足")
_LIMIT_REACHED = re.compile(r"\bbilling hard limit\b")

#: A key that ran into the limit set on it says nothing about the account.
_KEY_LIMIT = re.compile(r"\bkey\b(?:\s+\w+){0,6}\s+limit\b")

_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")
_JOINED = re.compile(r"[\s_]+|(?<=\w)-(?=[^\W\d])")
#: ``credit_balance``, ``InsufficientBalance``: a name, read by itself.
_NAME = re.compile(r"\b\w*(?:[^\W_]_[^\W_]|[a-z][A-Z])\w*\b")
_THING = (
    r"(?:permission|scope|tool|function|field|param(?:eter)?|argument|property|attribute|header)s?"
)
#: Words that are the name of something: 'credits', the balance field, load
#: balance.
_NAMED = re.compile(
    rf"([`'\"])[\w.\[\]-]+\1|\b(?:load|{_THING})\s+(?:credit\s+)?(?:balance|credits?|quota|funds)\b",
    re.I,
)
_NOT = re.compile(r"\b(do|does|did|have|has|is|are|was|were)n'?t\b", re.I)
_ASIDE = re.compile(r"\(([^()]*)\)")


def _plain(text: str) -> str:
    """*text* as words: ``InsufficientBalance`` and ``insufficient_balance`` read alike."""
    return _JOINED.sub(" ", _CAMEL.sub(" ", text)).lower()


def _sentences(message: str) -> Iterator[str]:
    """Each thing *message* says about this account, as words."""
    text = _unquoted(own_words(_unquoted(message)))
    text = text.replace("\u2019", "'").replace("'ve", " have")
    text = _NOT.sub(r"\1 not", text)
    for line in _stated(text):
        for said in (_ASIDE.sub(" ", line), *_ASIDE.findall(line)):
            yield from map(_plain, _NAME.findall(said))
            yield _plain(_NAMED.sub("it", _NAME.sub("it", said)))


#: "5 per minute", "resets in 12 seconds", "retry in 3.2s", "3 / min".
_MOMENT = re.compile(
    r"\b(?:minutes?|seconds|rpm|tpm)\b|\b(?:a|per|each|every|one)\s+(?:second|sec|min)\b|"
    r"(?:/|\b(?:\d+m)?\d+(?:\.\d+)?)\s?(?:second|secs?|mins?|s)\b"
)
#: A monthly quota is not back in a moment, whatever else has a limit by the
#: minute, and neither is one that takes 86400 seconds.
_LONGER = re.compile(
    r"\b(?:(?:hour|week|month|year)(?:s|ly)?|days?|daily)\b|\b\d+[hd](?:\d+m|\b)|"
    r"\b(?:\d{4,}(?:\.\d+)?\s?s(?:ec(?:ond)?s?)?|\d{3,}\s?min(?:ute)?s?)\b"
)


def _clears_soon(*texts: str) -> bool:
    """Whether a quota is one by the minute, or back within minutes."""
    plain = _plain(_LINK.sub(" ", "\n".join(texts)))
    return bool(_MOMENT.search(plain)) and not _LONGER.search(plain)


def _reading(code: str, kind: str, message: str) -> str | None:
    """What an error says is gone, as a code: the account, or a minute's quota."""
    found = None
    # One by one, so two of them never read as one sentence.
    for plain in (_plain(code), _plain(kind), *_sentences(message)):
        if _KEY_LIMIT.search(plain):
            continue
        if _NO_MONEY.search(plain) or _UNPAID.search(plain):
            return INSUFFICIENT_CREDITS
        if _LIMIT_REACHED.search(plain):
            return QUOTA_EXHAUSTED
        if _NO_QUOTA.search(plain):
            if not _clears_soon(code, kind, message):
                return QUOTA_EXHAUSTED
            found = RATE_LIMITED
    return found


def spent_code(status: int, code: str, kind: str, message: str) -> str | None:
    """The code of a refusal that says the account is spent, else ``None``.

    *code*, *kind* and *message* are the error's own ``code``, ``type`` and
    sentence. Only a 400, 403 or 429 is read: a 402 says it by itself, and
    any other status has a meaning of its own.
    """
    if status not in _SAYS_IT_IN_WORDS:
        return None
    found = _reading(code, kind, message)
    return found if found in CREDIT_CODES else None


#: "No quota is configured for this model" is about the model. A balance is
#: not here: rate limits name it in advice, and the shapes above tell.
_NAMES_QUOTA = re.compile(r"(?<!\bno )quota|billing", re.I)
_ABOUT_A_THING = re.compile(rf"\b{_THING}\b", re.I)


def names_quota(code: str, kind: str, message: str) -> bool:
    """Whether a 429 names the quota or the bill at all (TD-5363).

    That is enough for this status, unless the sentence is advice or about a
    permission, a tool or a field, or the limit clears within minutes.
    """
    if _clears_soon(code, kind, message):
        return False
    stated = _stated(_unquoted(message))
    said = (line for line in stated if not _ABOUT_A_THING.search(line))
    return any(_NAMES_QUOTA.search(text) for text in (code, kind, *said))


def spent_status(code: object, kind: object, message: object) -> int | None:
    """The status for an error inside a 200 that names none and says so.

    Without one it would pass for a server failure. An empty account is not
    asked again; a minute's quota is, as the rate limit it is.
    """
    found = _reading(str(code or ""), str(kind or ""), str(message or ""))
    if found is None:
        return None
    return 402 if found == INSUFFICIENT_CREDITS else 429
