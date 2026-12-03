"""Does a finished reply say the work is still going? (TD-5428)

A model can end its turn on "Next I'll extract the open actions" and call
no tool. :func:`announced_next_step` finds such a reply, in English and
Spanish, from the reply's text alone. The loop only asks it about a reply
that made no tool call.

Only the model's own prose is read (``follow_through_text.py``), from its
end. Two ways to match:

- a still-working or next-step phrase, in the last two sentences of the
  last paragraph (:data:`PHRASES`);
- the last sentence is first person and future with a time cue ("I'll run
  the tests now", "Luego revisaré los registros"), or says the work is
  under way ("Running the tests now").

A reply that hands the turn to the person never matches: a request, a
permission ask or a condition on them near the end, or a question. Nor do
bare acknowledgements, offers, standing habits or talk the reply delivers
itself. A missed announcement ends the turn as before, while a false match
sends a finished model back to work, so when in doubt it does not match.
"""

from __future__ import annotations

import re

from .follow_through_text import prose_paragraphs

#: Phrases that say the work goes on, as folded by the text module.
PHRASES: tuple[str, ...] = (
    # English
    "i'm still working",
    "i am still working",
    "next i'll",
    "next, i'll",
    "next i will",
    "next, i will",
    "next i'm going to",
    "next, i'm going to",
    "now i'll",
    "now, i'll",
    "now i will",
    "now, i will",
    "now i'm going to",
    "now, i'm going to",
    "i'll now",
    "i will now",
    "i'm now going to",
    "let me now",
    "let me next",
    "i'll keep working",
    "i'll keep going",
    "i'll continue with the rest",
    "i'll continue with the remaining",
    "i will continue with the rest",
    "i will continue with the remaining",
    "moving on to",
    # Spanish
    "a continuación voy a",
    "a continuación, voy a",
    "ahora voy a",
    "ahora, voy a",
    "ahora mismo voy a",
    "luego voy a",
    "después voy a",
    "ahora procedo a",
    "ahora déjame",
    "déjame ahora",
    "sigo trabajando",
    "sigo en ello",
    "todavía estoy trabajando",
    "aún estoy trabajando",
    "continuaré con los demás",
    "continuaré con el resto",
    "seguiré con los demás",
    "seguiré con el resto",
    "continúo con el resto",
)

#: Phrases that need more than their words: (reported as, pattern).
_PHRASE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # "Still working on the report." with no subject.
    ("still working on", re.compile(r"^still working on\b")),
    # Only with a verb after it: "lo siguiente es lo que encontré" is a lead-in.
    (
        "lo siguiente es",
        re.compile(r"(?<!\w)lo siguiente es \w+(?:ar|er|ir)(?:l[oa]s?)?(?!\w)"),
    ),
)

# ── A closing "Next: <step>" (TD-5437) ─────────────────────────────────
# The progress check writes its notes as "Next: <step>", and models copy the
# form to end a reply that still has a step to take. The same line also ends
# finished replies that leave the step to the person ("Next: merge it once CI
# passes"), and no word list can tell every such step apart. So the line
# counts only when its step is read-only or diagnostic: looking something
# up, running the tests, or a read-only command. A misread then costs a look,
# never a merge, a payment or a deletion. A deny list on the rest of the
# reply, and the nudge's own "answer BLOCKED if the step is the user's", are
# the second and third layers.

#: Read-only or diagnostic verbs, as the step's first word.
_LOOK_WORK = (
    "analyse",
    "analyze",
    "audit",
    "check",
    "compare",
    "diff",
    "enumerate",
    "examine",
    "fetch",
    "find",
    "grep",
    "inspect",
    "investigate",
    "locate",
    "look",
    "measure",
    "parse",
    "probe",
    "profile",
    "query",
    "read",
    "reproduce",
    "scan",
    "search",
    "test",
    "trace",
    "verify",
)
_SPANISH_LOOK_WORK = (
    "analizar",
    "buscar",
    "comparar",
    "comprobar",
    "examinar",
    "inspeccionar",
    "investigar",
    "leer",
    "listar",
    "localizar",
    "medir",
    "rastrear",
    "reproducir",
    "revisar",
    "verificar",
)


def _gerunds(verbs: tuple[str, ...]) -> set[str]:
    forms: set[str] = set()
    for verb in verbs:
        forms.add(verb + "ing")
        if verb.endswith("e") and not verb.endswith("ee"):
            forms.add(verb[:-1] + "ing")
        # map -> mapping. An extra form for a verb that does not double
        # ("auditting") matches nothing.
        if re.search(r"[^aeiou][aeiou][bdgmnpt]$", verb):
            forms.add(verb + verb[-1] + "ing")
    return forms


_LOOK_VERB = "|".join(
    sorted(map(re.escape, _LOOK_WORK + _SPANISH_LOOK_WORK), key=len, reverse=True)
)
_LOOK_ONLY = re.compile(rf"(?:{'|'.join(map(re.escape, _LOOK_WORK + _SPANISH_LOOK_WORK))})$")
_LOOK_GERUND = "|".join(sorted(map(re.escape, _gerunds(_LOOK_WORK)), key=len, reverse=True))
#: "run the tests", "rerun the failing test", "run the full suite", "run the build".
_RUN_CHECKS = (
    r"(?:re-?)?run(?:ning)? (?:(?:the |all |every |a |one )?(?:\w+ ){0,2}"
    r"(?:tests?|suite|specs?|linters?|lint|type ?checks?|checks?|benchmarks?|build)"
    r"|pytest|vitest|jest|mypy|ruff|tsc|cargo test|go test|npm test)\b"
)
#: "Next:", "Next step:", "Next up:", "Next step -", and the Spanish forms.
_NEXT_LEAD = (
    r"^_?(?:next(?: step| up| action)?|siguiente(?: paso)?|pr[oó]ximo paso)_?"
    r"\s*(?::_?|\s[-\u2014\u2013]|[\u2014\u2013])\s*"
)
_NEXT_LINE = re.compile(_NEXT_LEAD + rf"(?:(?:{_LOOK_VERB})\b|{_RUN_CHECKS}|x\b)")
#: "The next step is to run the suite." / "The remaining work is checking ...".
_NEXT_IS = re.compile(
    r"^(?:the )?(?:only )?(?:next|remaining) (?:step|work) is "
    rf"(?:to (?:{_LOOK_VERB})\b|(?:to )?{_RUN_CHECKS}|(?:{_LOOK_GERUND})\b)"
    rf"|^(?:el )?(?:siguiente|pr[oó]ximo) paso es (?:{_LOOK_VERB})\b"
)
#: A step that opens with inline code counts only for a read-only command.
_READ_ONLY_CODE = re.compile(
    r"^(?:web_fetch|web_search|fs_read|fs_list|grep|rg(?!.*--pre)|cat|ls|head|tail|wc|stat|du|df"
    r"|jq|git (?:log|status|diff|show|blame)|gh (?:pr|run|issue) (?:view|list|checks|diff))\b"
)
#: Redirection or command substitution: never read-only.
_SHELL_WRITES = re.compile(r"[<>]|\$\(|`|--output\b|\s-o\s")
#: One action only: after "and", "then", a comma or a semicolon the next word
#: is another look-up verb, an article or a stand-in, never a new verb
#: ("Next: inspect the VM and terminate it").
_JOIN = re.compile(
    r"(?:[,;:&+]|&&|\s-\s|\u2014|\u2013|\u2192|->|\band\b|\bthen\b|\bafter that\b"
    r"|\bplus\b|\bas well as\b|\bor\b|\bto\b|\bby\b|\bwith\b|\bvia\b|\busing\b|\bbefore\b"
    r"|\bso\b|\by\b|\be\b|\bo\b|\bluego\b|\bdespu[eé]s\b|\bpara\b|\bcon\b)"
    r"\s*(?:then\s+|luego\s+)?(\w+)"
)
_AFTER_JOIN = frozenset(
    {
        "the",
        "a",
        "an",
        "its",
        "their",
        "both",
        "all",
        "each",
        "every",
        "any",
        "this",
        "that",
        "these",
        "those",
        "our",
        "my",
        "x",
        "el",
        "la",
        "los",
        "las",
        "un",
        "una",
        "sus",
        "su",
        # Thinking, not doing: "... to recover what remains and determine the step".
        "determine",
        "identify",
        "understand",
        "see",
        "figure",
        "learn",
        "list",
        "separate",
        "distinguish",
        "rule",
        "narrow",
        "what",
        "which",
        "why",
        "how",
        "whether",
        "qué",
        "si",
        "running",
        "from",
        "in",
        "on",
        "at",
        "of",
        "for",
    }
)
#: What a person owns, matched on the raw text from the start of the paragraph
#: above the "Next" line's paragraph to the end of the reply (inline code, quotes and
#: fenced blocks after it included): shipping, deciding, paying, signing in,
#: what cannot be undone, production, and the person themself. Stems catch
#: most forms ("merging", "migration", "approval").
_PERSON_OWNS = re.compile(
    r"\b(?:merg|deploy|releas|publi|approv|decid|decision|choos|choice|purchas|submit|review"
    r"|production|credential|password|passcode|registrar|invoice|account|login|log in|sign in"
    r"|sign-in|signoff|sign-off|2fa|mfa|api key|secret|checkout|check out|refund|upload|payout"
    r"|transfer|charg|countersign|stripe|credit card|real card|webhook|pagerduty|opsgenie)"
    r"|\b(?:ship|push|pick|pay|buy|sign|send|sent|email|e-mail|mail|post|prod|click|tap|cart"
    r"|wire|sms|text|paid)(?:s|es|d|ed|ped|ing|ping|ting|ment|ments)?\b"
    # The person: "your password", "test it yourself".
    r"|\b(?:you|your|yours|yourself|yourselves)\b"
    # Spanish.
    r"|\b(?:fusi[oó]n|fusion|desplieg|despleg|publi|lanza|lanzo|lanzó|aprob|aprueb"
    r"|decid|decisi|elig|eleg|escog|firm|producci|contraseñ|cuenta|pag[aáoóuúü]|pagué"
    r"|compr(?!ob)[aáoóeé]|env[ií][aáoóeé]|mand[aáoóeé])"
    r"|\b(?:tu|tus|usted|ustedes|vos)\b",
    re.IGNORECASE,
)
#: Changes that cannot be undone or that run or rewrite things, matched from
#: the "Next" line's own paragraph to the end: "Installed X." above a "Next:
#: run the tests" says what was done, not what comes next.
_CHANGES = re.compile(
    r"\b(?:delet|remov|restart|reboot|shutdown|migrat|uninstall|rollback|roll back|rollout"
    r"|installer|kubectl|terminat|destroy|purg|prun|wipe|truncat|revok|kill|flush|overwrit"
    r"|replac|borr|elimin|reinici|migra)"
    r"|\binstall(?:s|ing|ers?)?\b|\bappl(?:y|ies|ying)\b|\bcheck-?ins?\b"
    r"|\bcheck(?:ed|ing)? in (?:the |this |that |my |our )?(?:fix|fixes|change|changes|code"
    r"|commit|work|patch|flight|hotel|files?)\b"
    r"|\b(?:drop|reset|force)(?:s|es|d|ed|ped|ing|ping|ting)?\b|\brm\s+-"
    r"|--(?:fix|write|update|snapshot-update)\b|\bruff format\b|\bblack\b|\bprettier\b",
    re.IGNORECASE,
)
#: "with" or "con", a determiner, and up to three words: someone, unless one
#: of the words is a tool or data ("verify with a SQL query").
_WITH_SOMEONE = re.compile(
    r"\b(?:with|con)\s+(?:(?:the|a|an|my|our|your|their|his|her|el|la|los|las|un|una|mi|mis"
    r"|tu|su|nuestro|nuestra)\s+)?(`?[\w-]+`?)(?:\s+(`?[\w-]+`?))?(?:\s+(`?[\w-]+`?))?",
    re.IGNORECASE,
)
_TOOL_WORDS = frozenset(
    {
        "query",
        "queries",
        "request",
        "requests",
        "tool",
        "tools",
        "debugger",
        "profiler",
        "flag",
        "flags",
        "option",
        "options",
        "filter",
        "regex",
        "pattern",
        "test",
        "tests",
        "sample",
        "samples",
        "fixture",
        "fixtures",
        "copy",
        "dry-run",
        "verbose",
        "breakpoint",
        "breakpoints",
        "log",
        "logs",
        "trace",
        "traces",
        "timeout",
        "value",
        "values",
        "file",
        "files",
        "path",
        "url",
        "page",
        "browser",
        "devtools",
        "inspector",
        "sql",
        "http",
        "https",
        "curl",
        "grep",
        "jq",
        "python",
        "json",
        "yaml",
        "metrics",
        "dashboard",
        "schema",
        "data",
        "dataset",
        "input",
        "inputs",
        "payload",
        "x",
        "strace",
        "gdb",
        "tcpdump",
        "wireshark",
        "consulta",
        "petición",
        "registro",
        "registros",
        "archivo",
        "archivos",
        "datos",
        "prueba",
        "pruebas",
        "herramienta",
        "previous",
        "last",
        "earlier",
        "baseline",
        "run",
        "runs",
        "version",
        "versions",
        "build",
        "builds",
        "output",
        "outputs",
        "result",
        "results",
        "commit",
        "branch",
        "main",
        "snapshot",
        "reference",
        "expected",
        "original",
        "anterior",
        "versión",
        "resultado",
        "resultados",
    }
)
#: People and groups: "the data team" is someone, whatever word comes before.
_PERSON_WORDS = frozenset(
    {
        "team",
        "teams",
        "owner",
        "owners",
        "maintainer",
        "maintainers",
        "officer",
        "officers",
        "group",
        "folks",
        "people",
        "staff",
        "department",
        "committee",
        "crew",
        "squad",
        "lead",
        "leads",
        "manager",
        "managers",
        "admin",
        "admins",
        "author",
        "authors",
        "reviewer",
        "reviewers",
        "user",
        "users",
        "vendor",
        "supplier",
        "client",
        "customer",
        "customers",
        "support",
        "lawyer",
        "attorney",
        "accountant",
        "doctor",
        "dentist",
        "nurse",
        "airline",
        "agent",
        "broker",
        "contractor",
        "landlord",
        "bank",
        "seller",
        "buyer",
        "boss",
        "hr",
        "equipo",
        "responsable",
        "dueño",
        "cliente",
        "proveedor",
    }
)
#: Reaching someone or something that pages, sells or costs money.
_CONTACT = re.compile(
    r"\b(?:on|en) (?:ebay|amazon|craigslist|etsy|facebook marketplace)\b"
    r"|\bpag(?:ed|ing)\b|\bon[- ]call\b|\balert pages?\b"
    r"|\bpages?\b[^.\n]{0,40}\b(?:sre|rotation|engineer|duty|team|secondary|primary)\b"
    r"|\bpage (?:the |an? |our )?(?:engineer|team|someone|somebody|him|her|them|ops)\b"
    r"|\b(?:test |real )?orders?\b(?! to\b)"
    r"|\blive (?:store|site|server|system|database|db|environment|api)\b"
    r"|\bon an? (?:(?:new|fresh|spot|gpu|cloud|bigger|larger) )+"
    r"(?:vm|instance|server|machine|box|node|cluster|pod)\b"
    r"|\b(?=\w*\d)\w+ instance\b",
    re.IGNORECASE,
)


def _reaches_someone(text: str) -> bool:
    if _CONTACT.search(text):
        return True
    for found in _WITH_SOMEONE.finditer(text):
        words = [w.strip("`").casefold() for w in found.groups() if w]
        # A tool or data word, a flag ("-v"), a number, or code: not a person.
        if any(w in _PERSON_WORDS for w in words):
            return True
        if "`" in found.group(0) or any(
            w in _TOOL_WORDS or w.startswith("-") or w.isdigit() for w in words
        ):
            continue
        return True
    return False


_LIST_LINE = re.compile(r"^\s*(?:[-*+\u2022]|\d+[.)])\s")
_FENCE_LINE = re.compile(r"^\s*(?:```|~~~)")
#: A raw line that opens with a "Next" lead, after markdown emphasis and a list marker.
_RAW_LEAD = re.compile(
    r"(?:^\s*(?:(?:[-*+\u2022]|\d+[.)])\s+)?|[.!?)\u2026]\s+)[*_]{0,2}"
    r"(?:next|the next|the only|the remaining|remaining|only remaining|siguiente"
    r"|el siguiente|pr[oó]ximo|el pr[oó]ximo)\b",
    re.IGNORECASE,
)
_CODE_SPAN = re.compile(r"`([^`\n]+)`")


def _lead_line(raw: str) -> tuple[int, list[str]] | None:
    """The index of the last prose line with a "Next" lead, and the raw lines."""
    lines = raw.replace("\r\n", "\n").split("\n")
    fenced = False
    found: int | None = None
    for index, line in enumerate(lines):
        if _FENCE_LINE.match(line):
            fenced = not fenced
            continue
        if fenced or line.startswith(("    ", "\t")) or line.lstrip().startswith((">", "|", "#")):
            continue
        if _RAW_LEAD.search(line):
            found = index
    return None if found is None else (found, lines)


def _read_only_code(span: str) -> bool:
    """A name ("config.yaml", "~/logs"), or commands that are all read-only and write nothing."""
    if _SHELL_WRITES.search(span):
        return False
    name = span.strip()
    if not re.search(r"\s|[|;&]", name) and re.search(r"[./~]", name):
        # "config.yaml", "~/logs": a name, unless it is run ("./cleanup").
        runs = name.startswith(("./", "../", "/usr/", "/bin/", "/sbin/", "bin/", "scripts/"))
        return not runs and not name.endswith((".sh", ".ps1", ".bat", ".cmd", ".command"))
    parts = [part.strip() for part in re.split(r"\|\|?|&&?|;", span)]
    return all(_READ_ONLY_CODE.match(part) for part in parts if part)


def _one_action(sentence: str) -> bool:
    sentence = re.sub(r"(?<!\w)[*_]+|[*_]+(?!\w)", " ", sentence)
    for joined in _JOIN.finditer(sentence):
        word = joined.group(1)
        if word in _AFTER_JOIN or word.isdigit() or _LOOK_ONLY.match(word):
            continue
        # "... and run the camera tests": running checks is a look too.
        if re.match(_RUN_CHECKS, sentence[joined.start(1) :]):
            continue
        return False
    return True


def _next_line(sentence: str, raw: str) -> str | None:
    """ "next:" when *sentence* is a closing "Next: <read-only step>" line, else ``None``."""
    if not (_NEXT_LINE.match(sentence) or _NEXT_IS.match(sentence)):
        return None
    if not _one_action(sentence):
        return None
    located = _lead_line(raw)
    if located is None:
        return None
    index, lines = located
    if _LIST_LINE.match(lines[index]):
        return None
    start = index
    while start > 0 and lines[start - 1].strip():
        start -= 1
    # The paragraph above is read too: "ready to merge." then "Next: check CI".
    above = start - 1
    while above > 0 and not lines[above].strip():
        above -= 1
    while above > 0 and lines[above - 1].strip():
        above -= 1
    tail = "\n".join(lines[max(above, 0) :])
    own = "\n".join(lines[start:])
    if _PERSON_OWNS.search(re.sub(r"[_.]", " ", tail)) or _reaches_someone(own):
        return None
    if _CHANGES.search(re.sub(r"[_.]", " ", own)):
        return None
    # A fenced block after the "Next" line is a command to run: never a look.
    after = lines[index + 1 :]
    if any(_FENCE_LINE.match(line) or line.startswith(("    ", "\t")) for line in after):
        return None
    if any(not _read_only_code(span) for span in _CODE_SPAN.findall("\n".join(lines[start:]))):
        return None
    # Code right after the lead is the step itself: a read-only command, not a name.
    lead = _RAW_LEAD.search(lines[index])
    rest = lines[index][lead.end() :] if lead else ""
    first = re.match(
        r"(?:\s+(?:step|up|action|paso))?[*_]{0,2}\s*(?::|-|\u2014|\u2013)[*_]{0,2}\s*`([^`\n]+)`",
        rest,
    )
    if first and not _READ_ONLY_CODE.match(first.group(1).strip()):
        return None
    # Quoted text right after the lead is someone's words, not a step.
    quotes = "\"'\u201c\u2018\u00ab"
    if re.search(rf"(?::|\s-|\u2014|\u2013)\s*[*_]{{0,2}}[{quotes}]", lines[index]):
        return None
    return "next:"


# ── Hand-backs: the turn is the person's now ────────────────────────────

#: What a person is asked to do, as an English or Spanish imperative.
_ASKS = (
    r"(?:reply|respond|answer|send|pick|choose|select|paste|share|provide|give|confirm|approve"
    r"|say|type|upload|attach|drop|grant|allow|tell|let|decide|specify|check|review|click|press"
    r"|run|open|add|set|enter|fix|merge|restart)"
)
_HAND_BACK = re.compile(
    # A request that starts the sentence or a clause: "Pick an option and ...".
    r"(?:^|[;:\u2014\u2013(]\s*|\s-\s+)(?:(?:please|just|then|or|and|so|ok|okay|also|first)[, ]+)?"
    r"(?:reply|respond|answer|send|pick|choose|select|paste|provide|confirm|approve)\b"
    # Any request that the reply then answers: "Merge it and I'll ...".
    r"|(?:^|[.;:\u2014\u2013(]\s*)(?:(?:please|just|then|or|so|ok|okay|also|first)[, ]+)?"
    + _ASKS
    + r"\b[^;]*?(?:\band\b|\bthen\b|,)\s*i(?:'ll| will| can)\b"
    r"|^(?:(?:a|one|just)\s+)?(?:(?:quick|simple)\s+)?(?:yes|ok|okay|word|confirmation"
    r"|thumbs[- ]up|nod)\b.*\bi(?:'ll| will)\b"
    # Asked of the person by name.
    r"|\b(?:send|give|show|tell|point|message|email|ping)\s+me\b"
    r"(?!\s+(?:a\s+)?(?:moment|second|minute|sec)\b)"
    r"|\b(?:share|paste|send)\b[^,;.]{0,40}\bwith me\b"
    r"|\blet me (?:know|see|have)\b|\bjust say\b|\bsay (?:the word|so|yes|go)\b|\bsay[- ]so\b"
    r"|\bup to you\b|\bplease\b|\b(?:can|could|would|will) you\b|\bneed you\b"
    r"|\byou(?:'ll| will)? (?:need|have) to\b|\bi(?:'ll| will)? need (?:you|your)\b"
    r"|\b(?:want|like) me to\b|\b(?:should|shall) i\b|\b(?:do|would) you (?:want|like|prefer)\b"
    # A condition on the person.
    r"|\b(?:if|once|when|after|as soon as|until|before) you(?:'re|'ve|'d)?\b"
    r"|\b(?:once|after|upon|pending|with|on) your\b|\bif your\b"
    r"|\byou (?:should|must|choose|decide|pick|confirm|approve)\b|\bso i can\b"
    r"|\b(?:over|defer) to you\b|\byour (?:move|turn)\b"
    # A wait the reply names.
    r"|\b(?:once|when|as soon as|until) i (?:have|get|hear|receive)\b|\bpending\b"
    r"|\b(?:hold(?:ing)?(?: on)?|stand(?:ing)? by) until\b|\bstanding by\b"
    r"|\buntil (?:\w+ ){1,3}(?:agrees|confirms|approves|replies|answers)\b"
    # Their permission or answer.
    r"|\byour (?:call|choice|permission|approval|go[- ]ahead|ok|okay|confirmation|answer|reply"
    r"|input|sign[- ]?off|say[- ]so|decision|response|consent|thumbs[- ]up|instructions)\b"
    r"|(?<!i'll )(?<!will )(?<!to )\bgo[- ]ahead\b(?!\s+(?:and|with)\b)"
    r"|\b(?:with|need|needs|for|grant|have) (?:\w+ )?permission\b"
    r"|\b(?:once|after|if|when|until) (?:\w+ ){0,3}(?:approved|confirmed|authori[sz]ed)\b"
    r"|\bapproval (?:first|before|to proceed)\b|\b(?:waiting|wait) (?:for|on) (?:you|your|approval"
    r"|confirmation|the go)\b|\bawaiting\b|\b(?:i'll|i will) (?:now )?wait\b"
    # Spanish
    r"|\b(?:p[aá]same(?:l[oa]s?)?|dime(?:l[oa])?|av[ií]same|conf[ií]rm(?:a|ame|alo|amelo)"
    r"|env[ií]ame(?:l[oa]s?)?|m[aá]ndame(?:l[oa]s?)?|ind[ií]came|dame|cu[eé]ntame|escr[ií]beme"
    r"|comp[aá]rte(?:me|lo|melo)|responde(?:me)?|cont[eé]sta(?:me)?|elige|escoge|selecciona"
    r"|aprueba(?:lo)?|apru[eé]balo|autor[ií]za(?:me|lo)?|adj[uú]nta(?:me|lo)?|s[uú]beme(?:lo)?"
    r"|h[aá]zmelo saber|d[eé]jame saber|avisa|di(?: que)? s[ií])\b"
    r"|\bt[uú] (?:dir[aá]s|eliges|mandas)\b|\ba tu (?:elecci[oó]n|criterio)\b"
    r"|\b(?:una vez|cuando|en cuanto|despu[eé]s de que|hasta que) (?:\w+ ){0,2}"
    r"(?:aprobad|confirmad|autorizad)[oa]\b"
    r"|\b(?:cuando|si|en cuanto|una vez que|despu[eé]s de que|hasta que|antes de que) "
    r"(?:t[uú] )?(?:(?:me|te|lo|la|los|las) )?"
    r"(?:me|te|quieras|puedas|prefieras|confirmes|autorices|apruebes|digas|des"
    r"|env[ií]es|mandes|pases|compartas|elijas|respondas|est[eé]s|tengas|quieres|prefieres"
    r"|puedes|confirmas|autorizas|apruebas|necesitas|deseas|gustas)\b"
    r"|\b(?:tu|su) (?:permiso|aprobaci[oó]n|confirmaci[oó]n|respuesta|visto bueno|ok"
    r"|autorizaci[oó]n|decisi[oó]n|orden|se[nñ]al)\b"
    r"|\bquieres que\b|\bte parece\b|\b(?:qu[eé]|cu[aá]l) prefieres\b|\bpor favor\b"
    r"|\b(?:puedes|podr[ií]as)\b|\bnecesito (?:que|tu|su|la|el|los|las|un|una)\b"
    r"|\bnecesitar[eé] (?:que|tu)\b"
    r"|\bt[uú] decides\b|\bcomo (?:quieras|prefieras)\b|\bdepende de ti\b"
    r"|\b(?:espero|esperar[eé]|esperando) (?:tu|su|a que)\b|\ba la espera\b"
)
#: "when you're offline" describes the thing being built, not a wait.
_NOT_THE_PERSON = re.compile(
    r"\bwhen you(?:'re| are) (?:back )?(?:offline|online)\b"
    r"|\bwhen you (?:scroll|hover|resize)\b"
)

# ── Sentences that are not a step ───────────────────────────────────────

# "... and let you know the results" does not take the step back.
_REPORT_BACK = re.compile(
    r",?\s*\b(?:and|then)\s+(?:then\s+)?(?:(?:i'll|i will)\s+)?(?:then\s+)?let you know\b"
    r"|,?\s*\b(?:y|e)\s+(?:(?:luego|despu[eé]s)\s+)?te\s+"
    r"(?:aviso|avisar[eé]|cuento|contar[eé]|digo|dir[eé])\b"
)
_WILL = r"(?:i'll|i will|i'm going to|i am going to|let me|voy a|d[eé]jame)"
_ADVERBS = r"(?:(?:now|then|also|just|next|ahora|luego|despu[eé]s)\s+)*"
#: Said, not done: the reply delivers it itself, or it is no work at all.
_TALK = (
    r"(?:summari[sz]e|explain|clarify|recap|walk you through|break (?:it|this|that) down"
    r"|describe|answer|mention|say|admit|note that|be (?:honest|clear|brief|direct|frank"
    r"|here|around|ready|waiting|available|happy|glad|quiet|done)"
    r"|note (?:the|that)|add (?:(?:one|a) (?:caveat|clarification"
    r"|point|thing|word|quick note)|that)|give you|show you|tell you|let you|point out|need"
    r"|stop|pause|wait|hold|leave|remember|keep (?:that|this|it) in mind|wrap (?:this |it )?up"
    r"|rest|go now|sign (?:off|out)|log off|end (?:this|the) (?:session|chat|conversation)"
    r"|have to (?:decline|stop)|take my leave|(?:treat|take) (?:that|this|it) (?:as|into)"
    r"|resumir|explicar(?:te)?|aclarar|comentar|mencionar|se[nñ]alar|decir(?:te)?|responder"
    r"|contestar|mostrarte|contarte|darte"
    r"|a[ñn]adir (?:una|un) (?:advertencia|aclaraci[oó]n|nota)"
    r"|esperar|parar|dejarlo|recordar|ser|estar)"
)
_NOT_A_STEP = re.compile(
    # A condition that opens the sentence, or an offer's tail. "I'll check if
    # it builds" is a step.
    r"^(?:if|si)\b|[,;(]\s*if (?:that|so|needed|necessary|anything|there|it)\b"
    r"|\bif (?:needed|necessary|that (?:helps|works|would help)|anything (?:else|changes))\b"
    r"|\bunless\b|\bwhenever\b|\bwhen (?:they|it|that|there) (?:exist|exists|arrive|arrives)\b"
    r"|\bpor ahora\b"
    # Offers and sign-offs.
    r"|\bin case you\b|\bhappy to\b|\bglad to\b|\bfeel free\b|\bbe here\b|\baround if\b"
    r"|\b(?:any|your) (?:follow[- ]?up )?questions\b|\bthat(?:'s| is) (?:all|everything|it)\b"
    r"|\baqu[ií] estar[eé]\b|\bestoy (?:aqu[ií]|a (?:tu|su) disposici[oó]n)\b"
    r"|\bquedo (?:atent[oa]|pendiente)\b|\bcon gusto\b|\bencantad[oa]\b|\beso es todo\b"
    r"|\bte (?:aviso|avisar[eé]|digo|dir[eé]|cuento|contar[eé])\b|\bcualquier (?:duda|pregunta)\b"
    # Delivered in the same breath, or not work.
    rf"|\b{_WILL}\s+{_ADVERBS}{_TALK}\b"
    r"|\bas[ií] (?:lo )?har[eé]\b|\bwill do\b|\b(?:lo )?tendr[eé] en cuenta\b|\brecordar[eé]\b"
    r"|\bsi (?:hace falta|es necesario)\b|\bi won't\b"
    r"|\bi(?:'ll| will| am|'m)? (?:not|never|no longer)\b|\bno har[eé]\b"
    r"|\bno (?:voy a|vamos a|continuar[eé]|seguir[eé])\b|\blo dejo (?:aqu[ií]|as[ií])\b"
    r"|\b(?:leave it|end it|hold off) (?:there|here|for now)\b"
    # Standing habits and other days.
    r"|\bfrom now\b|\bfrom here on\b|\bgoing forward\b|\bin (?:the )?future\b"
    r"|\bnext (?:time|week|month|year|session)\b|\bde ahora en adelante\b"
    r"|\ba partir de ahora\b|\ben el futuro\b|\ben adelante\b|\bla pr[oó]xima vez\b"
)

# ── A future with a time cue, or work under way ─────────────────────────

# Where a clause may start, so "everything I'll need" is not an announcement.
_CLAUSE = (
    r"(?:^|[,;:.!\u2014\u2013(]\s*|\s-\s+|"
    r"\b(?:and|so|then|now|next|that|okay|ok|y|luego|ahora|despu[eé]s|continuaci[oó]n|mismo)"
    r"\s+)"
)
_FUTURE = (
    re.compile(
        _CLAUSE + r"(i'll|i will|i shall|i'm going to|i am going to|i'm about to"
        r"|i am about to|let me)\s+[a-z]+"
    ),
    re.compile(_CLAUSE + r"(voy a|vamos a|procedo a|paso a|d[eé]jame|perm[ií]teme)\s+\w+"),
)
# The simple future, first person singular: -aré, -eré, -iré and the irregulars.
_SPANISH_FUTURE = re.compile(r"\b(\w{2,}(?:ar|er|ir)é|har[eé]|pondr[eé]|compondr[eé])(?!\w)")
_NOT_VERBS = frozenset({"seré", "estaré", "querré", "esperaré", "avisaré", "quedaré", "necesitaré"})

_OPENER = r"^(?:(?:ok(?:ay)?|alright|great|good|right|sure|and|so|y|vale|bien)[,.]?\s+)?"
# Only verbs that are work: "Passing now." and "Nothing now." are not.
_DOING = (
    r"(?:(?:re-?)?(?:running|checking|reading|building|testing|writing|scanning|starting)"
    r"|searching|fetching|updating|fixing|creating|adding|removing|deleting|editing|applying"
    r"|installing|deploying|pushing|committing|opening|reviewing|analy[sz]ing|inspecting"
    r"|verifying|generating|compiling|extracting|grouping|collecting|gathering|drafting"
    r"|preparing|implementing|refactoring|renaming|migrating|launching|querying|downloading"
    r"|uploading|parsing|processing|formatting|linting|investigating|digging|tracing"
    r"|profiling|benchmarking|working on|looking (?:at|into|for|through)|moving on)"
)
_HACIENDO = (
    r"(?:ejecutando|revisando|comprobando|leyendo|buscando|compilando|probando|actualizando"
    r"|corrigiendo|escribiendo|creando|añadiendo|eliminando|editando|aplicando|instalando"
    r"|desplegando|analizando|generando|extrayendo|preparando|investigando|trabajando en)"
)
#: "Running the tests now." The "now" must close its clause, so that
#: "Building now takes two minutes." is not work under way.
_UNDER_WAY = (
    re.compile(
        _OPENER + rf"(?:(?:i'm|i am)\s+)?(?:now\s+|just\s+)?({_DOING})\b"
        r"(?!\s+(?:is|are|was|were|has|have|had)\b)[^;:]*?\bnow\b"
        r"(?=\s*(?:$|[.!\u2026,\u2014\u2013-]|and\b))"
    ),
    re.compile(
        _OPENER + rf"(?:now,?\s+(?:(?:i'm|i am)\s+)?|(?:i'm|i am)\s+now\s+)({_DOING})\b"
        r"(?!\s+(?:is|are|was|were|has|have|had)\b)"
    ),
    re.compile(
        _OPENER + rf"(?:ahora(?: mismo)?,?\s+)?(?:estoy\s+)?({_HACIENDO})\b"
        r"[^;:]*?\bahora(?: mismo)?\b(?=\s*(?:$|[.!\u2026,\u2014\u2013-]|y\b))"
    ),
    re.compile(_OPENER + rf"ahora(?: mismo)?,?\s+(?:estoy\s+)?({_HACIENDO})\b"),
)

_ACK_WORDS = (
    r"(?:understood|got it|sure(?: thing)?|ok(?:ay)?|noted|will do|of course|absolutely"
    r"|fine by me|makes sense|all right|alright|thanks?(?: you)?(?: for [^.!,]{1,30})?"
    r"|perfecto|entendido|claro|vale|de acuerdo|desde luego|por supuesto|enterado|ok)"
)
_ACK = re.compile(rf"^{_ACK_WORDS}\b[^.!?]{{0,3}}[,\u2014\u2013-]?\s*\w", re.I)
_ACK_SENTENCE = re.compile(rf"^{_ACK_WORDS}[\s.!,\u2014\u2013-]*$", re.I)
#: A habit or preference the acknowledgement takes on, not work to do now:
#: "Understood. I'll use tabs." (the product owner: an acknowledgement opener
#: and a habit verb, not a time cue). Any other verb after an acknowledgement
#: is still a step ("Understood. I'll fix the paginator.").
_HABIT = re.compile(
    r"\b(?:i'll|i will|i'm going to|i am going to|we'll)\s+(?:always\s+|just\s+|also\s+)?"
    r"(?:use|keep|stick (?:to|with)|skip|avoid|call (?:it|them|this|that)|go with|treat"
    r"|remember|bear (?:that|it|this) in mind|keep (?:that|it|this) in mind|take (?:that|it|this)"
    r" into account|do (?:that|so|it|this)|leave|proceed (?:that|this) way|continue in"
    r"|follow|prefer|write in|reply in|answer in|stay|not)\b"
    r"|\b(?:as[ií] lo har[eé]|lo har[eé] as[ií]|lo tendr[eé] en cuenta|tendr[eé] en cuenta"
    r"|usar[eé]|mantendr[eé]|recordar[eé]|evitar[eé]|seguir[eé] (?:as[ií]|en|con)"
    r"|me quedo con|lo dejar[eé]|lo har[eé])\b"
    # A style the person asked for: "Vale, haré el resumen más corto."
    r"|\b(?:shorter|briefer|simpler|more concise|m[aá]s (?:cort[oa]s?|breves?|simples?"
    r"|concis[oa]s?|clar[oa]s?))\b",
    re.I,
)

#: Closing paragraph sentences read for a phrase, and for a question.
_PHRASE_WINDOW = 2
#: Closing sentences of the reply read for a hand-back, across paragraphs.
_HAND_BACK_WINDOW = 4


def announced_next_step(text: str) -> str | None:
    """The phrase that says *text* will go on working, or ``None``.

    The returned value is the list's phrase, the future-tense marker
    ("i'll", "voy a", "revisaré") or the verb under way ("running"), never
    a longer piece of the reply.
    """
    paragraphs = prose_paragraphs(text)
    if not paragraphs:
        return None
    window = paragraphs[-1][-_PHRASE_WINDOW:]
    if any(_is_question(sentence) for sentence in window):
        return None
    recent = [sentence for paragraph in paragraphs for sentence in paragraph]
    if any(_hands_back(sentence) for sentence in recent[-_HAND_BACK_WINDOW:]):
        return None
    for sentence in reversed(window):
        step = _as_step(sentence)
        found = None
        if step is not None:
            # A "Next" step counts only as the reply's last sentence (TD-5437).
            last_sentence = sentence is window[-1]
            found = _phrase(step) or (_next_line(step, text) if last_sentence else None)
        if found:
            return found
    last = _as_step(window[-1])
    if last is None or _acknowledged_habit([_REPORT_BACK.sub("", x) for x in window]):
        return None
    return _timed_future(last) or _under_way(last)


def _acknowledged_habit(sentences: list[str]) -> bool:
    """An acknowledgement, then a habit verb: "Understood. I'll use tabs." is no step.

    An acknowledgement before real work is still a step ("Sure, I'll run the
    tests now.", "Understood. I'll fix the paginator.").
    """
    last = sentences[-1]
    opens = _ACK.match(last) or (len(sentences) > 1 and _ACK_SENTENCE.match(sentences[-2]))
    return bool(opens) and _HABIT.search(last) is not None


def _hands_back(sentence: str) -> bool:
    return _HAND_BACK.search(_NOT_THE_PERSON.sub(" ", sentence)) is not None


def _as_step(sentence: str) -> str | None:
    """*sentence* without its report-back tail, or ``None`` if it is no step."""
    step = _REPORT_BACK.sub("", sentence)
    return None if _NOT_A_STEP.search(step) else step


def _phrase(sentence: str) -> str | None:
    for phrase in PHRASES:
        if re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", sentence):
            return phrase
    return next((name for name, found in _PHRASE_PATTERNS if found.search(sentence)), None)


def _timed_future(sentence: str) -> str | None:
    for pattern in _FUTURE:
        match = pattern.search(sentence)
        if match:
            return match.group(1)
    for match in _SPANISH_FUTURE.finditer(sentence):
        if match.group(1) not in _NOT_VERBS:
            return match.group(1)
    return None


def _under_way(sentence: str) -> str | None:
    for pattern in _UNDER_WAY:
        match = pattern.search(sentence)
        if match:
            return match.group(1)
    return None


def _is_question(sentence: str) -> bool:
    return sentence.rstrip(" \"')]*_").endswith("?") or sentence.startswith("¿")
