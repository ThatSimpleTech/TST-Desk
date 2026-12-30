"""Which lines of a reply only say how far the work is (TD-5612).

At the end of a job the app asks how the goal stands. An agent that writes the answer out does
it in lines such as "Step 2 of 2 is done and the goal is reached", or in a list of how each
item was checked. The owner wants none of that in the chat. Beside it may stand what the
person needs in order to decide, so a line goes only when all of it is such talk, and never
for one word in it. In doubt it is shown.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .late import late_re as re
from .sentences import sentences

#: A sentence that says how far the work is, and nothing about the work itself.
_PROGRESS = re.compile(
    r"\b(?:the|your|this|whole|overall)\s+goals?\s+(?:is|are|has\s+been|have\s+been)\b.{0,20}?"
    r"\b(?:met|reached|achieved|complete[d]?|done|fulfilled|satisfied)\b"
    r"|\bsteps?\s+\d+(?:\s+of\s+\d+|\s+(?:to|and)\s+\d+)?\s+(?:is|are|was|were|has|have)\b"
    r".{0,20}?\b(?:done|finished|complete[d]?|closed|ticked|met|covered|checked|verified)\b"
    r"|\b(?:all|both|every|each|\d+)(?:\s+of)?(?:\s+(?:the|my|\w+))?(?:\s+\w+)?"
    r"\s+(?:steps?|items?|tasks?)(?:\s+(?:on|in|of)\s+(?:the|my)\s+(?:punch\s+|to-?do\s+|task\s+)?list)?"
    r"\s+(?:is|are|was|were|has\s+been|have\s+been)(?:\s+\w+)?"
    r"\s+(?:done|finished|complete[d]?|closed|ticked|met|covered|checked|verified|reviewed)\b"
    r"|\breview\s+round\b.{0,12}?\b(?:complete[d]?|done|clean|finished|passed|over|found\s+(?:nothing|no))\b"
    r"|\b(?:check|compar|review|verif|weigh)\w*\b.{0,60}\b(?:against|with|to)\s+"
    r"(?:the\s+|your\s+|their\s+|each\s+)?(?:(?:original|user['\u2019]s|approved)\s+)?"
    r"(?:requests?|requirements?|goal|plan|steps|items)\b"
    r"|\b(?:re-?)?(?:check|verif|test|review)(?:ed|ied)\s+(?:(?:it|everything|all\s+of\s+it)\s+)?"
    r"(?:again|once\s+more|afresh)\b\W{0,3}(?:all|everything|it)\b.{0,12}"
    r"\b(?:fine|good|green|right|in\s+order|passes)\b"
    r"|\bobjetivo\s+(?:est\u00e1|se\s+ha|queda|ha\s+sido|se)\b.{0,20}\b(?:cumpli|alcanza|logra)\w*"
    r"|\bpasos?\s+\d+\s+de\s+\d+\s+(?:est\u00e1|queda|se)\b|\bronda\s+de\s+revisi\u00f3n\b.{0,12}\bsin\b"
    r"|\btodos\s+los\s+pasos\s+(?:est\u00e1n|quedan|se\s+han)\b"
    r"|\bziel\s+(?:ist|wurde)\b.{0,20}\b(?:erreicht|erf\u00fcllt)\b"
    r"|\bschritte?\s+\d+\s+von\s+\d+\s+(?:ist|sind|wurde)\b"
    r"|\balle\s+(?:\w+\s+)?schritte\s+(?:sind|wurden)\b",
    re.IGNORECASE,
)
#: Beside such a sentence these say no more: that all is there, that nothing is missing.
_NOTHING_LEFT = re.compile(
    r"^\W*(?:so\s+|and\s+)?(?:nothing\s+(?:\w+\s+){0,3}(?:missing|left|open|to\s+(?:do|fix|change))"
    r"|(?:everything|all)\s+(?:is|are)\s+(?:done|there|ready|complete|in\s+place)"
    r"|no\s+(?:problems?|issues?|gaps?|changes?)\s+(?:\w+\s+)?(?:found|needed|left)"
    r"|no\s+falta\s+nada|todo\s+est\u00e1\s+(?:listo|hecho)|es\s+fehlt\s+nichts"
    r"|alles\s+ist\s+(?:fertig|da))\b[^,;:]*$",
    re.IGNORECASE,
)
#: It tells how the work was checked or compared.
CHECKS = re.compile(
    r"\b(?:re-?)?(?:check|verif|test|confirm|compar|review|inspect|screenshot|grep)"
    r"|\bre-?(?:ran|run|read|render)|\bexit (?:code|status|0)|\bpass(?:ed|es)?\b|\bfresh"
    r"|\b(?:goal|punch list|request(?:ed|s)?|bar)\b"
    r"|\bnothing (?:\w+ )?(?:changed|to (?:fix|change))"
    r"|\bunchanged\b|\bstill (?:stands?|holds?)\b"
    r"|\b(?:comprob|comprueb|verific|revis|prueba|captura|objetivo|sin cambios|compar)"
    r"|(?:pr\u00fcf|kontroll|getestet|vergl[ie]i?ch|best\u00e4tig|bildschirm|\bziel|unver\u00e4ndert)",
    re.IGNORECASE,
)
#: The line above a list of how each item was checked.
_LIST_OF_CHECKS = re.compile(
    r"\breview\s+round\b|\bpunch[- ]list\b|\b(?:re-?|fresh(?:ly)?\s+)(?:check|ran|run|read|verif)"
    r"|\bchecked\s+(?:afresh|again|fresh)\b|\bhow\s+(?:each|every)\b.{0,30}\bcheck"
    r"|\b(?:each|every)\s+(?:item|step|point)\b"
    r"|\bcada\s+(?:punto|paso)\b|\brevisado\s+de\s+nuevo\b"
    r"|\bjede[rns]?\s+(?:punkt|schritt)\b|\bnochmals?\s+gepr\u00fcft\b",
    re.IGNORECASE,
)
#: A sentence that begins with a second look, and says that all is as it should be.
_LOOKED_AGAIN = re.compile(
    r"^\W*(?:(?:a\s+)?fresh(?:ly)?\s+)?re-?(?:check|verif|ran\b|read\b|run\b)\w*", re.IGNORECASE
)
_AS_IT_SHOULD = re.compile(
    r"[\u2713\u2714\u2705]|\b(?:verified|confirm(?:ed|s)|pass(?:es|ed)?|intact|unchanged|correct(?:ly)?|"
    r"match(?:es|ed)?|as\s+(?:expected|asked)|"
    r"exit(?:ed)?\s+(?:code\s+)?0|verificad[oa]s?|comprobad[oa]s?|confirmad[oa]s?|sin\s+cambios)\b"
    r"|gepr\u00fcft|best\u00e4tigt|unver\u00e4ndert",
    re.IGNORECASE,
)
#: Something is missing or wrong, something was changed, or the person has something to do:
#: that is for them.
_FOR_THEM = re.compile(
    r"\?|\bnot\b|n['\u2019]t\b|\b(?:cannot|never|missing|lacks?|fail\w*|wrong|error|broken|but|"
    r"except|however|although|though|instead|until|unless|once|wait\w*|needs?|must|should|please|"
    r"pending|still|open|you|your|yours|refus\w+|reject\w+|denied|block\w*|crash\w*|"
    r"warn\w*|unable|unclear|unknown|conflict\w*|differs?|mismatch\w*|bounc\w+|back|too)\b"
    r"|\b(?:only|remaining)\s+(?:\w+\s+){0,2}(?:part|piece|thing|item|one|step|work|question)\b"
    r"|\b(?:fixed|changed|corrected|added|removed|replaced|updated|renamed|moved|rewrote|rewritten|"
    r"widened|adjusted)\b"
    r"|\b(?:correg\w+|corrig\w+|cambi\u00e9|a\u00f1ad\w+|quit\u00e9|arregl\w+|actualic\u00e9)\b"
    r"|\b(?:ge\u00e4ndert|korrigiert|behoben|erg\u00e4nzt|entfernt|ersetzt)\b"
    r"|\bno\s+(?:se|hay|est\w+|funciona\w*|pued\w+|pude|pudo|tengo|es|son|aparece\w*)\b"
    r"|\bsin\b(?!\s+cambios)|\b(?:falta\w*|pero|salvo|excepto|a\u00fan|todav\u00eda|debes?|puedes?|"
    r"tu|tus|usted|hasta|fall[ao]\w*)\b"
    r"|\b(?:nicht|kein\w*|fehl\w*|aber|jedoch|au\u00dfer|noch|bis|bitte|muss|musst|sollte\w*|"
    r"du|dein\w*|sie|ihr\w*)\b",
    re.IGNORECASE,
)
#: These say that all is well, though they hold such a word.
_ALL_WELL = re.compile(
    r"\bnothing\s+(?:else\s+)?(?:is\s+|was\s+)?(?:still\s+)?(?:missing|open|broken|wrong)\b"
    r"|\bno\s+falta\s+nada\b"
    r"|\bnothing\s+(?:(?:else|was|has|been|had)\s+)*changed\b"
    r"|\bstill\s+(?:all\s+)?(?:\w+\s+)?(?:present|there|in\s+place|intact|correct|holds?|stands?|"
    r"pass(?:es|ing)?|unchanged)\b"
    r"|\bes\s+fehlt\s+nichts\b|\bno\s+(?:problems?|issues?|errors?|gaps?|changes?)\b"
    r"|\byour?\s+(?:request|goal|plan)\b|\byou\s+(?:asked|wanted|requested)\b"
    r"|\bnot\s+(?:one\s+)?(?:failed|missing)\b",
    re.IGNORECASE,
)
_FENCE = re.compile(r"[ \t]*(?:`{3,}|~{3,})")
_HEADING = re.compile(r"^\s*#{1,6}\s|^\s*(?:\*\*|__)[^*_]+(?:\*\*|__)\W*$|:[\s*_]*$")
_ITEM = re.compile(r"\s*(?:[-*\u2022]|\d+[.)])\s+")


def _for_them(text: str) -> bool:
    return _FOR_THEM.search(_ALL_WELL.sub("", text)) is not None


def only_progress(line: str) -> bool:
    """Whether all of *line* says how far the work is: one sentence of it does, and the others
    tell of the checks, or that nothing is missing. A heading belongs to what stands below it."""
    if _HEADING.search(line) or _for_them(line):
        return False
    parts = sentences(_ITEM.sub("", line, count=1))
    found = [
        _PROGRESS.search(part) is not None
        or (_LOOKED_AGAIN.match(part) is not None and _AS_IT_SHOULD.search(part) is not None)
        for part in parts
    ]
    return any(found) and all(
        is_one or CHECKS.search(part) or _NOTHING_LEFT.search(part)
        for is_one, part in zip(found, parts, strict=True)
    )


@dataclass
class ProgressLines:
    """Reads a reply line by line. :meth:`next` says of each whether it is for the app.

    *lists*: a report stands. Then what a list of checks says to be as it should goes too, and
    only the rest of the list is news. *checks*: the goal is met besides. Then so does every
    line that tells how the work was checked: the app has asked for nothing else.
    """

    lists: bool = False
    checks: bool = False
    fenced: bool = False
    _in_list: bool = False

    def next(self, line: str) -> Literal["say", "think", "head"]:
        """``head``: it stands above a list of checks, and goes with the first item that does."""
        if _FENCE.match(line):
            self.fenced = not self.fenced
            return "say"
        if self.fenced or not line.strip():
            return "say"
        if self._in_list and _ITEM.match(line):
            goes = self.checks or _AS_IT_SHOULD.search(line) is not None
            return "think" if goes and not _for_them(line) else "say"
        begins = CHECKS if self.checks else _LIST_OF_CHECKS
        self._in_list = (
            (self.lists or self.checks)
            and line.rstrip(" \t*_").endswith(":")
            and not _for_them(line)
            and begins.search(line) is not None
        )
        if self._in_list:
            return "head"
        hides = only_progress(line) or (
            self.checks and CHECKS.search(line) is not None and not _for_them(line)
        )
        return "think" if hides else "say"


def split_progress(text: str, *, lists: bool = False, checks: bool = False) -> tuple[str, str]:
    """*text* for the person, and what of it is for the app. No letter is lost. For *lists*
    and *checks* see :class:`ProgressLines`."""
    reads = ProgressLines(lists, checks)
    lines = text.split("\n")
    sides = [reads.next(line) for line in lines]
    head: int | None = None
    for at, side in enumerate(sides):
        if side == "head":
            head, sides[at] = at, "say"
        elif side == "think" and head is not None and _ITEM.match(lines[at]):
            sides[head] = "think"
    say: list[str] = []
    for at, line in enumerate(lines):
        if sides[at] == "think":
            continue
        # Two empty lines around one that went are one.
        if line.strip() or not (at and sides[at - 1] == "think" and not (say and say[-1].strip())):
            say.append(line)
    think = [line for line, side in zip(lines, sides, strict=True) if side == "think"]
    return "\n".join(say) if any(map(str.strip, say)) else "", "\n".join(think)
