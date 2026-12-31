"""Whether a reply ends by saying what the agent will do next.

A turn that changed nothing and ends with "I'll build it now" has only said so, and nothing
follows it. The agent is asked once then (``todo_loop.py``). These words decide only
whether to ask: a promise they miss ends the turn as before, and a reply they take for
one costs a short question. English, Spanish, German, French and Portuguese. Words that
name nobody who does it ("The chart is next.") count only where there is work they can
mean: they also answer a question.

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
        r"\"[^\"\n]+\"|\u201c[^\u201d\n]+\u201d|\u00ab[^\u00bb\n]+\u00bb|\u201e[^\u201c\u201d\n]+[\u201c\u201d]"
        r"|(?<!\w)'\w[^\n]*?\w[.!?,]?'(?!\w)",
        r"^[ \t*_]*(?:hi|hello|hey|dear|good\s+(?:morning|afternoon|evening)|hola|estimad[oa]s?|"
        r"querid[oa]s?|buen[oa]s\s+(?:d[i\u00ed]as|tardes|noches)|"
        r"hallo|liebe[rs]?|sehr\s+geehrte[rs]?|guten\s+(?:tag|morgen|abend)|"
        r"bonjour|bonsoir|salut|ch(?:er|\u00e8re)s?|madame|monsieur|"
        r"ol[a\u00e1]|prezad[oa]s?|car[oa]s?|bom\s+dia|boa\s+(?:tarde|noite))"
        r"\b[^\n]{0,60}[,:][*_ \t]*\n"
        r".*?(?:^[ \t]*-{3,}[ \t]*$|\Z|^(?:best|kind|warm|regards|thanks|cheers|sincerely|yours|"
        r"saludos|atentamente|gracias|un\s+(?:abrazo|saludo)|"
        r"(?:mit|viele|liebe|beste)\s+(?:\w+\s+)?gr\u00fc(?:\u00df|ss)en?|danke|"
        r"cordialement|bien\s+\u00e0|merci|atenciosamente|obrigad[oa]|(?:um\s+)?abra\u00e7os?|"
        r"cumprimentos)\b[^\n]{0,30},?[ \t]*\n+[^\n]+$)",
    )
]

#: A text for the person after its colon: the rest of the sentence, or the next paragraph.
_GIVEN = re.compile(
    r"(\b(?:says?|said|reads?|drafts?|letter|e-?mail|message|caption|post|translat\w+|sentence|"
    r"english|spanish|your?\s+(?:\w+\s+)?(?:could|can|might)|dice|borrador|carta|correo|mensaje|"
    r"frase|traducci[o\u00f3]n|ingl[e\u00e9]s|espa[n\u00f1]ol|german|french|portuguese|"
    r"sagt|entwurf|brief|nachricht|satz|\u00fcbersetzung|englisch|deutsch|franz\u00f6sisch|"
    r"dit|brouillon|lettre|courriel|phrase|traduction|anglais|allemand|fran\u00e7ais|"
    r"diz|rascunho|mensagem|tradu\u00e7\u00e3o|alem\u00e3o|franc\u00eas|portugu\u00eas)\b"
    r"[^\n.!?:]*:)"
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
    r"(?:starting|beginning|getting\s+started|working\s+on|on\s+it)\b|"
    r"(?:(?:moving|going|carrying)\s+on|continuing|proceeding)\s+(?:to|with)\s+(?!you\b)\w)"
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

#: German verbs that begin nothing: "Jetzt sehe ich den Fehler", "Ich nutze jetzt SQLite".
_ICH = (
    r"(?!(?:habe|bin|sehe|glaube|denke|finde|meine|hoffe|brauche|warte|verstehe|kenne|wei\u00df|"
    r"nutze|benutze|verwende|"
    r"w\u00fcrde|h\u00e4tte|w\u00e4re|k\u00f6nnte|empfehle|rate|bleibe|lasse|bitte)\b)"
)
#: French ones: "Maintenant, je vois".
_JE = (
    r"(?!(?:ne|utilise|vois|pense|crois|sais|suis|peux|dois|attends|comprends|trouve|recommande|sugg\u00e8re|"
    r"propose|voudrais|pourrais|reste|connais|laisse|te|vous)\b|n')"
)
#: What is worked on in steps. "Dann addiere ich die Steuer" and "Puis je fais la somme" tell
#: how something is reckoned as often as what comes next (TD-5605).
_ICH_MACHE = (
    r"(?:mache|schreibe|baue|erstelle|teste|pr\u00fcfe|f\u00fcge|lege|setze|\u00e4ndere|erg\u00e4nze|"
    r"korrigiere|behebe|repariere|starte|beginne|k\u00fcmmere|aktualisiere|\u00fcberarbeite|passe|"
    r"gehe|fange)"
)
_JE_FAIS = (
    r"(?:passe|cr\u00e9e|\u00e9cris|teste|ajoute|corrige|v\u00e9rifie|lance|construis|modifie|mets|"
    r"commence|r\u00e9pare|pr\u00e9pare|m'\w+|fais\s+(?:les?|la)\s+(?:tests?|pages?|tableaux?|menus?))"
)
_NEXT_IN_GERMAN = (
    r"\bich\s+werde\s+(?!(?:\w+\s+)?(?:nicht|nie|warten|bleiben|immer|oft)\b)\w"
    r"|(?<!,\s)\bwerde\s+ich\s+(?!(?:nicht|nie|warten|bleiben|immer)\b)\w"
    r"|\bich\s+(?:beginne|starte|fange|lege\s+(?:jetzt\s+|gleich\s+)?los|k\u00fcmmere\s+mich)\b"
    rf"|\bich\s+{_ICH}\w+e\s+(?:mich\s+)?(?:jetzt|nun|gleich|als\s+n\u00e4chstes|sofort)\b(?!\s+nicht)"
    rf"|(?:^|[,;.])\W*(?:jetzt|nun|als\s+n\u00e4chstes|gleich)\s+{_ICH}\w+e\s+ich\b(?!\s+nicht)"
    rf"|(?:^|[,;.])\W*(?:danach|dann|anschlie\u00dfend)\s+{_ICH_MACHE}\s+ich\b(?!\s+nicht)"
    r"|^\W*weiter\s+(?:geht(?:'|\s+e)s\s+)?mit\s+\w"
    r"|\blass(?:en\s+sie)?\s+mich\s+(?!(?:es\s+)?wissen\b)\w"
)
_NEXT_IN_FRENCH = (
    r"\bje\s+vais\s+(?!(?:attendre|devoir|avoir|\u00eatre|rester|laisser)\b)"
    r"(?:(?!pas\b)[\w']+\s+){0,3}?(?:\w')?\w+(?:er|ir|re)\b"
    r"|\bje\s+(?:(?:commence|continue|poursuis|reprends)(?!\s+(?:toujours|souvent|de)\b)|"
    r"passe\s+(?:maintenant\s+|ensuite\s+)?(?:\u00e0(?!\s+la\s+ligne\b)|au|aux)|m'(?:en\s+)?occupe|m'attaque|m'y\s+mets|me\s+mets)\b"
    rf"|(?:^|[,;.])\W*(?:maintenant|\u00e0\s+pr\u00e9sent)\W+je\s+{_JE}\w"
    rf"|(?:^|[,;.])\W*(?:ensuite|puis)\W+je\s+{_JE_FAIS}\b"
    r"|\bj(?:e\s+(?:l(?:e\s+|a\s+|es\s+|'))?|')(?!(?:attendrai|resterai|serai|aurai|pourrai|devrai|saurai|laisserai)\b)\w+rai\b(?!\s+pas)"
    r"|\blaisse[sz]?-moi\s+(?!savoir\b)\w|^\W*passons\s+(?:maintenant\s+)?(?:\u00e0|au|aux)\b"
)
_NEXT_IN_PORTUGUESE = (
    r"\b(?:vou|vamos)\s+(?:(?:agora|j\u00e1)\s+)?(?!(?:esperar|aguardar|precisar|ficar|ter|ser|"
    r"estar|deixar|parar)\b)\w+[aeio\u00f4]r\b"
    r"|\b(?:come\u00e7o|continuo|prossigo)\s+(?:agora|com|pel[ao]|por)\b"
    r"|\bpasso\s+(?:agora\s+)?(?:para|ao|\u00e0|aos|\u00e0s)\s+(?!passo\b)\w"
    r"|\bdeix(?:e-me|a\s+eu|e\s+eu)\s+(?!saber\b)\w"
    r"|\b(?!(?:esperarei|aguardarei|ficarei|estarei|precisarei|deixarei|pararei)\b)\w+(?:ar|ir)ei\b"
    r"|\b(?:(?:escrev|l|mov|resolv|desenvolv|preench)er|far|por)ei\b"
)
_NEXT_ELSEWHERE = re.compile(
    f"{_NEXT_IN_GERMAN}|{_NEXT_IN_FRENCH}|{_NEXT_IN_PORTUGUESE}",
    _FLAGS,
)

#: What comes next, with nobody named who does it: "The chart is next."
_COMES_NEXT = re.compile(
    rf"(?:{_WELL}|[,;\u2013\u2014]\s*(?:and\s+)?)next(?:\s+up)?\s+(?:is|are|comes?)\s+"
    r"(?!(?:your?|yours|up\s+to|for\s+you|what|whether)\b)\w"
    r"|^(?!.*\b(?:what|who|which|whatever|your?)\b).*(?:\b(?:is|are|comes?)|'s)\s+next\W*$"
    rf"|{_WELL}lo\s+siguiente\s+(?:es|son)(?!\s+(?:tuy?[oa]?|que)\b)\s+\w"
    r"|\b(?:es|son)\s+(?:lo|el|la|los|las)\s+siguientes?\W*$"
    r"|^\W*als\s+n\u00e4chstes\s+(?:kommt|kommen|folgt|folgen|ist|sind)\s+(?!(?:du|sie|ihr)\b)\w"
    r"|\b(?:kommt|kommen|ist|sind)\s+als\s+n\u00e4chstes(?:\s+dran)?\W*$"
    r"|^\W*(?:ensuite|puis)\W+(?:vient|viennent)\s+\w"
    r"|^\W*(?:a\s+seguir|em\s+seguida|depois)\W+(?:vem|v\u00eam)\s+\w",
    _FLAGS,
)

_DAY = (
    r"(?:tomorrow|tonight|(?:(?:on|next|this)\s+)?(?:mon|tues|wednes|thurs|fri|satur|sun)day|"
    r"next\s+(?:week|month|year)|ma\u00f1ana|(?:el|este)\s+(?:pr[o\u00f3]ximo\s+)?"
    r"(?:lunes|martes|mi[e\u00e9]rcoles|jueves|viernes|s[a\u00e1]bado|domingo)|"
    r"la\s+(?:pr[o\u00f3]xima\s+semana|semana\s+que\s+viene)|"
    r"morgen|\u00fcbermorgen|(?:am\s+)?(?:mon|diens|donners|frei|sams|sonn)tag|(?:am\s+)?mittwoch|"
    r"n\u00e4chste\s+woche|demain|(?:lun|mar|mercre|jeu|vendre|same)di|dimanche|"
    r"la\s+semaine\s+prochaine|amanh\u00e3|(?:segunda|ter\u00e7a|quarta|quinta|sexta)-feira|"
    r"(?:na\s+)?(?:pr\u00f3xima\s+semana|semana\s+que\s+vem))"
)
#: It is a rule for the chat, or for another day, or words that somebody else says.
_NOT_NOW = re.compile(
    r"\b(?:from\s+(?:now|here)\s+on|going\s+forward|(?:a\s+partir\s+de|desde)\s+ahora|"
    r"(?:de\s+ahora\s+)?en\s+adelante|ab\s+(?:jetzt|sofort)|k\u00fcnftig|in\s+zukunft|"
    r"d\u00e9sormais|dor\u00e9navant|\u00e0\s+partir\s+de\s+maintenant|\u00e0\s+l'avenir|"
    r"a\s+partir\s+de\s+agora|daqui\s+(?:em|para|pra)\s+(?:diante|frente))\b"
    r"|^\W*siempre\b|\u00e9\s+siempre\b"
    rf"|\b(?:ich|je|eu)\b.{{0,200}}\b{_DAY}\b|^\W*{_DAY},?\s+(?:\w+\s+ich|je|eu|vou)\b"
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
    r"|\bno\s+(?:l[oa]s?\s+)?(?:voy|vamos|\w+r\u00e9)\b"
    r"|\b(?:wenn|sobald|falls|bevor|bis|nachdem)\s+(?:du|sie|ihr)\b"
    r"|\b(?:sag|sagt|gib|gebt|schick|schickt|zeig|zeigt|sagen\s+sie|geben\s+sie|schicken\s+sie)\s+"
    r"(?:es\s+)?(?:mir|bescheid)\b|\bmelde\s+dich\b|\blass\s+(?:es\s+)?mich\s+(?:es\s+)?wissen\b"
    r"|\b(?:si|quand|lorsque|d\u00e8s\s+que|une\s+fois\s+que|apr\u00e8s\s+que|avant\s+que|"
    r"jusqu'\u00e0\s+ce\s+que)\s+(?:tu|vous)\b"
    r"|\b(?:dis|dites|envoie|envoyez|donne|donnez|montre|montrez|confirme|confirmez)-(?:le-)?moi\b"
    r"|\b(?:fais|faites|laisse|laissez)-moi\s+savoir\b"
    r"|\b(?:se|quando|assim\s+que|caso|depois\s+que|at\u00e9\s+que|antes\s+que)\s+"
    r"(?:voc\u00eas?|(?:o|a)\s+senhora?)\b"
    r"|\b(?:me\s+(?:diga|avise|envie|mande|mostre|confirme)|(?:diga|avise|envie|mande|mostre)-me)\b"
    r"|\bn\u00e3o\s+(?:\w+\s+)?(?:vou|vamos|\w+rei)\b",
    _FLAGS,
)

#: A last sentence that only says how long it takes, after the promise.
_HOW_LONG = re.compile(
    r"\b(?:seconds?|moments?|minutes?|hours?|a\s+while|shortly|segundos?|momento|minutos?|"
    r"horas?|rato|sekunden?|minuten?|stunden?|augenblick|secondes?|instante?s?|heures?)\b",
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
    if len(sentences) > 1 and _HOW_LONG.search(last) and not _says_so(last):
        last = sentences[-2]
    if _WAITS.search(last) or _NOT_NOW.search(last):
        return False
    return _says_so(last) or (worked and _COMES_NEXT.search(last) is not None)


def _says_so(sentence: str) -> bool:
    return any(words.search(sentence) for words in (_NEXT, _NEXT_ELSEWHERE))
