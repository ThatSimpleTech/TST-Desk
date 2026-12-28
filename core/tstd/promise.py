"""Whether a reply ends by saying what the agent will do next.

A turn that changed nothing and ends with "I'll build it now" has only said so, and nothing
follows it. The agent is asked once then (``todo_loop.py``). These words decide only
whether to ask: a promise they miss ends the turn as before, and a reply they take for
one costs a short question. English and Spanish. Words that name nobody who does it ("The
chart is next.") count only where there is work they can mean: they also answer a question.

What counts is what the agent says of itself, about now. Quotes, code and a letter it
wrote for the person are taken out first. A rule for the chat ("from now on"), another
day, and words for doing nothing more ("I'll leave it") are no promise.
"""

from __future__ import annotations

from .goal_end import without_goal_line
from .late import late_re as re

_FLAGS = re.IGNORECASE
_TEXT = re.IGNORECASE | re.MULTILINE | re.DOTALL

#: Code and quotes, then a letter: from its greeting to its last lines, a rule, or the end.
_NOT_ITS_OWN = [
    re.compile(pattern, _TEXT)
    for pattern in (
        r"^[ \t]*(`{3,}|~{3,}).*?(?:^[ \t]*\1|\Z)",
        r"`[^`\n]+`|^[ \t]*>[^\n]*",
        r"\"[^\"\n]+\"|\u201c[^\u201d\n]+\u201d|\u00ab[^\u00bb\n]+\u00bb"
        r"|(?<!\w)'\w[^\n]*?\w[.!?,]?'(?!\w)",
        r"^[ \t*_]*(?:hi|hello|hey|dear|good\s+(?:morning|afternoon|evening)|hola|estimad[oa]s?|"
        r"querid[oa]s?|buen[oa]s\s+(?:d[i\u00ed]as|tardes|noches))\b[^\n]{0,60}[,:][*_ \t]*\n"
        r".*?(?:^[ \t]*-{3,}[ \t]*$|\Z|^(?:best|kind|warm|regards|thanks|cheers|sincerely|yours|"
        r"saludos|atentamente|gracias|un\s+(?:abrazo|saludo))\b[^\n]{0,30},[ \t]*\n+[^\n]+$)",
    )
]

#: A text for the person after its colon: the rest of the sentence, or the next paragraph.
_GIVEN = re.compile(
    r"(\b(?:says?|said|reads?|drafts?|letter|e-?mail|message|caption|post|translat\w+|sentence|"
    r"english|spanish|your?\s+(?:\w+\s+)?(?:could|can|might)|dice|borrador|carta|correo|mensaje|"
    r"frase|traducci[o\u00f3]n|ingl[e\u00e9]s|espa[n\u00f1]ol)\b[^\n.!?:]*:)"
    r"(?:[ \t]*\n\s*[^\n]+|[^\n.!?]*)",
    _FLAGS,
)

#: Past forms that end like a future: "prepar\u00e9", "gener\u00e9", "mir\u00e9".
_PAST = (
    r"(?:p|prep|comp|sep|decl|rep|disp|acl)ar|(?:esp|gen|recup|op|consid|num|sup|alt|lib|mod)er|"
    r"(?:m|g|t|ret|insp)ir"
)
#: "ya lo tengo" and the like: nothing is done with it.
_HAS = r"(?!(?:tengo|veo|dejo|entiendo|recuerdo|creo|conozco|uso)\b)"

#: With one of these behind it, it is no beginning: "Starting early gives you more time".
_NO_VERB = (
    r"(?!.*(?:,\s+(?!then|and|next)|"
    r"\b(?:is|are|was|can|will|would|could|should|may|might|means?|takes?|needs?|has|have|"
    r"helps?|gives?|makes?|lets?)\b))"
)

#: What may stand before the words that count: "Okay, moving on to the chart."
_WELL = (
    r"^\W*(?:(?:ok(?:ay)?|good|great|perfect|right|sure|thanks|yes|and|now|so|then|"
    r"vale|bien|perfecto|gracias|s[i\u00ed]|ahora|y)\b\W*)*"
)

#: What the agent says it will do itself, now.
_NEXT = re.compile(
    r"\bI(?:'ll|\s+will|\s+shall)\s+(?!(?:not|never|always|wait|be|stay|stand\s+by|hold|leave|"
    r"need|remember|assume|avoid|stop(?:\W*$|\s+(?:here|there|\w+ing))|rely|stick|"
    r"keep(?!\s+\w+ing\b|.*\band\b)|"
    r"ask\s+(?:you|first|before)|make\s+(?:\w+\s+)?mistakes)\b)\w"
    r"|\bI(?:'m|\s+am)\s+(?:(?:now|just)\s+)?(?:(?:going|about)\s+to\s+"
    r"(?!(?:wait|need|be|the|an?|my)\b)|"
    r"(?:starting|beginning|getting\s+started|working\s+on|on\s+it)\b)"
    r"|\blet\s+me\s+(?!(?:know|be|say|add\s+that\s+(?:this|the|it|you|we|they|there))\b)\w"
    r"|^(?!\W*for\b).*\blet's\s+(?:start|begin|get\s+started|get\s+going|go|do|build)\b"
    r"|^\W*(?:on\s+it|working\s+on\s+(?:it|this|that)|will\s+do)\b"
    rf"|^\W*(?:starting|beginning|working\s+on)\b{_NO_VERB}"
    r"|\b(?:voy|vamos)\s+a\s+(?!(?:esperar|necesitar|la|el|las|los|una?|mi)\b)\w"
    r"|\b(?!(?:esperar|estar|quedar|necesitar|recordar|tendr|podr|ser|sabr|habr|evitar|dejar|"
    rf"parar|preguntar|mantendr|{_PAST})\u00e9\b)"
    r"(?:\w+(?:ar|er|ir)|\w*(?:ondr|aldr|endr))\u00e9\b"
    r"|\b(?:d[e\u00e9]jame|perm[i\u00ed]teme)\s+\w"
    r"|\b(?:empiezo|comienzo|arranco|me\s+pongo)\b"
    r"|(?:^|[,;])\W*(?:y\s+)?(?:ahora(?:\s+mismo)?|enseguida|ya)\s+"
    rf"l[oa]s?\s+{_HAS}\w+o\b"
    rf"|\bl[oa]s?\s+{_HAS}\w+o\s+(?:ahora|enseguida|ya)\b"
    r"|\bmanos\s+a\s+la\s+obra\b|\bestoy\s+en\s+ello\b"
    rf"|{_WELL}(?:(?:moving|going|carrying)\s+on|continuing|proceeding|on)\s+(?:to|with)\s+"
    rf"(?!you\b){_NO_VERB}\w"
    rf"|{_WELL}(?:(?:sigo|contin[u\u00fa]o)\s+con|paso\s+al?(?!\s+paso\b))\s+\w",
    _FLAGS,
)

#: What comes next, with nobody named who does it: "The chart is next."
_COMES_NEXT = re.compile(
    rf"(?:{_WELL}|[,;\u2013\u2014]\s*(?:and\s+)?)next(?:\s+up)?\s+(?:is|are|comes?)\s+"
    r"(?!(?:your?|yours|up\s+to|for\s+you|what|whether)\b)\w"
    r"|^(?!.*\b(?:what|who|which|whatever|your?)\b).*(?:\b(?:is|are|comes?)|'s)\s+next\W*$"
    rf"|{_WELL}lo\s+siguiente\s+(?:es|son)(?!\s+(?:tuy?[oa]?|que)\b)\s+\w"
    r"|\b(?:es|son)\s+(?:lo|el|la|los|las)\s+siguientes?\W*$",
    _FLAGS,
)

_DAY = (
    r"(?:tomorrow|tonight|(?:(?:on|next|this)\s+)?(?:mon|tues|wednes|thurs|fri|satur|sun)day|"
    r"next\s+(?:week|month|year)|ma\u00f1ana|(?:el|este)\s+(?:pr[o\u00f3]ximo\s+)?"
    r"(?:lunes|martes|mi[e\u00e9]rcoles|jueves|viernes|s[a\u00e1]bado|domingo)|"
    r"la\s+(?:pr[o\u00f3]xima\s+semana|semana\s+que\s+viene))"
)
#: It is a rule for the chat, or for another day, or words that somebody else says.
_NOT_NOW = re.compile(
    r"\b(?:from\s+(?:now|here)\s+on|going\s+forward|(?:a\s+partir\s+de|desde)\s+ahora|"
    r"(?:de\s+ahora\s+)?en\s+adelante)\b|^\W*siempre\b|\u00e9\s+siempre\b"
    rf"|^\W*(?:today|hoy|{_DAY}),?\s+(?:I\b|(?:(?:me|te|l[oae]s?|se|nos)\s+)*(?:voy|\w+r\u00e9)\b)"
    r"|(?<!\bfor\s)(?<!\bfrom\s)(?<!\bof\s)(?<!\buntil\s)(?<!\bde\s)"
    r"(?<!\bpara\s)(?<!\bhasta\s)(?<!\bla\s)(?<!\besta\s)"
    rf"\b{_DAY}\W*$"
    r"|\b(?:says?|said|means?|reads)\s+(?:that\s+)?I\b|\bas\s+an?\s+(?:\w+\s+){1,3}I\b"
    r"|\bes\s+(?:\w+r\u00e9|empiezo|comienzo|arranco)\W*$",
    _FLAGS,
)

#: It waits for the person first, or says what it will not do.
_WAITS = re.compile(
    r"\b(?:if|once|when|whenever|after|as\s+soon\s+as|unless|until|before)\s+you(?:r|'\w+)?\b"
    r"|\b(?:tell|send|give|show)\s+me\b|\blet\s+me\s+know\b|\bsay\s+(?:the\s+word|so|yes)\b"
    r"|\b(?:si|cuando|en\s+cuanto|una\s+vez\s+que|hasta\s+que)\s+(?:(?:me|t[u\u00fa]|l[oa]s?)\s+)*"
    r"(?:quier|quieras|necesit|dig|confirm|aprueb|prefier|d[ae]s\b|env[i\u00ed]|pas)"
    r"|\b(?:av[i\u00ed]same|dime|d[i\u00ed]game|env[i\u00ed]ame|p[a\u00e1]same|m[a\u00e1]ndame|dame|"
    r"conf[i\u00ed]rmame)\b"
    r"|\bno\s+(?:l[oa]s?\s+)?(?:voy|vamos|\w+r\u00e9)\b",
    _FLAGS,
)

#: A last sentence that only says how long it takes, after the promise.
_HOW_LONG = re.compile(
    r"\b(?:seconds?|moments?|minutes?|hours?|a\s+while|shortly|segundos?|momento|minutos?|"
    r"horas?|rato)\b",
    _FLAGS,
)

_LISTED = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+")
_SENTENCES = re.compile(r"(?<=[.!?:\u2026])[)\]\"'*_`\u201d]*\s+")


def says_next(reply: str, *, worked: bool = True) -> bool:
    """Whether *reply* ends with what the agent will do next, and asks the person nothing.

    *worked*: there is work it can mean. Without any, words that name nobody are an answer:
    "Dark mode shipped in May. The mobile app is next."
    """
    text = re.sub("[\u2018\u2019]", "'", without_goal_line(reply))
    for other in _NOT_ITS_OWN:
        text = other.sub("it", text)
    text = _GIVEN.sub(r"\1\nit", text)
    lines = [line for line in text.split("\n") if line.strip()]
    # "I'll do these:" and its list end a reply together.
    if any(not _LISTED.match(line) for line in lines):
        while _LISTED.match(lines[-1]):
            lines.pop()
    if not lines:
        return False
    sentences = [part for part in _SENTENCES.split(lines[-1]) if part.strip()]
    last = sentences[-1]
    if last.rstrip(" *_`\"')").endswith("?"):
        return False
    if len(sentences) > 1 and _HOW_LONG.search(last) and not _NEXT.search(last):
        last = sentences[-2]
    if _WAITS.search(last) or _NOT_NOW.search(last):
        return False
    return any(words.search(last) for words in ((_NEXT, _COMES_NEXT) if worked else (_NEXT,)))
