"""The commands of a shell line, in order, and what joins them (TD-5520).

What a line's exit code says about the work depends on which command it came
from: ``pytest | tail -5`` ends with ``tail``'s. The scanner behind the
permission rules (:mod:`tstd.policy_shell_scan`) cuts the line; this module
keeps what stands between the pieces. Nothing here allows or refuses a
command.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from .policy_shell import host_dialects
from .policy_shell_scan import Scanner, Seg
from .policy_shell_words import brace_words, peel_all, program_name, unquote

#: What stands before a command: ``;`` is also a new line, ``""`` the start.
Joint = Literal["", ";", "&", "&&", "||", "|"]

_JOINT = re.compile(r"[ \t)]*(&&|\|\||\||&|)")
_SIGN = r"(&>>|&>|>>|>\||>&|>|<<<|<<-|<<|<&|<>|<)"
#: A redirect: a descriptor, the operator, and its target when it is glued on.
_REDIRECT = re.compile(rf"^[0-9]*{_SIGN}(.*)$", re.S)
_OPERATOR = re.compile(_SIGN)
_NOWHERE = re.compile(r"^(/dev/null|/dev/std(out|err)|nul)$", re.I)
_DESCRIPTOR = re.compile(r"^([0-9]+-?|-)$")
#: What the shell reads as text, by whether it is a POSIX one.
_QUOTED = {
    True: re.compile(r"""\\.|'[^']*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`""", re.S),
    False: re.compile(r"""\^.|"[^"]*\"""", re.S),
}
#: ``>| file`` is a ``>`` that also writes over a protected file; the scanner sees a pipe.
_OVERWRITE = re.compile(rf"({_QUOTED[True].pattern})|>\|", re.S)
_BOTH_STREAMS = re.compile(rf"({_QUOTED[True].pattern})|(?<!&)&>(>?)", re.S)
#: ``<<EOF``, ``<<-'EOF'``, and not ``<<<``.
_FEEDS = re.compile(r"""(?<!<)<<-?[ \t]*(?:(['"])([\w.+-]+)\1|\\?([\w.+-]+))""")
_CONDITIONS = frozenset({"if", "elif", "while", "until"})
#: ``$((n + 1))``, ``((n++))`` and ``[[ $a == b ]]``, where the scanner stops.
_SUM = re.compile(r"(\$|\bfor\s*)?\(\(((?:[^()]|\((?:[^()]|\([^()]*\))*\))*)\)\)")
_TEST = re.compile(r"\[\[(\s(?:(?!\[\[\s)[^\n])*?\s)\]\]")
#: A sum of one variable, and one that counts it up.
_ONE_NAME = re.compile(r"\s*\$?([A-Za-z_]\w*)\s*")
_NOT_ZERO = re.compile(r"\s*\$?([A-Za-z_]\w*)\s*(?:!=|>)\s*0\s*")
_COUNTS_UP = re.compile(r"\s*(?:\$?(\w+)\s*(?:\+\+|\+=?\s*[1-9]\d*)|\+\+\s*(\w+))\s*")
#: Two words side by side are a command: ``((cd api && npm test) || true)``.
_COMMAND = re.compile(r"\w\s+[\w\"'$]|\$\(|`")
_HOLDS_ONE = re.compile(r"[$<>]\(|`")
#: ``files=(a b)``, where the scanner stops too.
_LIST = re.compile(r"(?:(?<=[;&|\n \t])|^)([A-Za-z_]\w*\+?)=\([^()`]*\)")
#: What stands between two commands, and not between a group and its `2>&1`.
_APART = re.compile(r"[;&|\n]")
_SIGNS = re.compile(r"[()|&;<>]+")


@dataclass(frozen=True)
class Part:
    """One command of a line."""

    #: Its words as the program gets them, without wrappers, keywords,
    #: assignments and redirects. Empty for a bare ``fi`` or ``X=1``.
    words: tuple[str, ...]
    #: What stands between the command before it and this one.
    joint: Joint
    #: The files its output goes to.
    targets: tuple[str, ...] = ()
    #: It decides an ``if`` or a loop.
    condition: bool = False
    #: It was left running: the line went on without it.
    background: bool = False
    #: The text a heredoc feeds it.
    fed: tuple[str, ...] = ()
    #: The last text the line feeds it as the program gets it, which is the script of a
    #: ``bash <<'EOF'`` or a ``bash <<< "npm test"``.
    stdin: str = ""
    #: The file it reads instead: ``python3 < check.py``.
    source: str = ""
    #: What stands before the program: ``then``, ``FOO=1``, ``timeout 60``.
    led: tuple[str, ...] = ()
    #: The brackets of the groups that begin with it, and of those that end with it. The
    #: script of a shell that the line starts is a group too: it opens with ``[`` (TD-5605).
    opens: str = ""
    closes: str = ""
    #: How many ``$( … )`` it stands in. Those a command holds come right before it.
    depth: int = 0
    #: The files that the output of the groups which end with it goes to, named from the
    #: folder they began in: ``(cd api; npm test) > out.txt``.
    group_targets: tuple[str, ...] = ()
    #: The files that ``<`` feeds it.
    sources: tuple[str, ...] = ()
    #: The commands of the ``$( … )`` in the texts it is fed, which the shell runs before it
    #: (TD-5605). They are in none of the :func:`parts`: what they print is only text.
    in_text: tuple[str, ...] = ()
    #: It is a command of a function: a ``return`` there leaves the function (TD-5608).
    in_function: bool = False
    #: Nobody can tell from the line what the shell does here: it is an ``eval``, or the
    #: call of a function whose end can't be told (TD-5608).
    unclear: bool = False

    @property
    def writes(self) -> bool:
        """Its output goes to a file."""
        return bool(self.targets or self.group_targets)

    @property
    def timed(self) -> bool:
        """It runs under ``timeout``, which ends with 124 when the time is up."""
        return any(program_name(word) in ("timeout", "gtimeout") for word in self.led)


def parts(command: str) -> list[Part] | None:
    """The commands *command* runs one after the other, or None when it cannot be cut.

    A command inside ``$( … )`` or backticks comes before the one whose word it
    makes, in a group of its own and one deeper.
    """
    scanner = _scanned(command)
    if not scanner.complete:
        return None
    command, segs = scanner.text, scanner.segs
    outer = [s for s in segs if not s.foreign and not any(_holds(o, s) for o in segs)]
    outer.sort(key=lambda s: s.start)
    if not outer:  # a comment
        return []
    found: list[Part] = []
    joint: Joint = ""
    apart = True
    opens = _brackets("(", command[: outer[0].start])
    for seg, after in zip(outer, [*outer[1:], None], strict=True):
        gap = _between(scanner, seg.end, after.start if after is not None else len(command))
        behind = _joint(gap)
        part, first = _part(seg, joint, background=behind == "&"), seg.raw_words()[:1]
        behind_group = found and found[-1].closes and not apart and _redirects(seg)
        if found and not part.words and (first == ["}"] or behind_group):
            # The end of a group, `}` or the `2>&1` after a `)`, is no command.
            last, ends = found[-1], ("}" if first == ["}"] else "") + _brackets(")", gap)
            if joint == "&" and last.background and first == ["}"]:
                # `{ npm test & }`: the tests were left running, and not the group (TD-5608).
                last = Part((), "&", depth=last.depth)
                found.append(last)
            found[-1] = replace(
                last,
                closes=last.closes + ends,
                background=part.background,
                group_targets=last.group_targets + part.targets,
                in_text=last.in_text + part.in_text,
            )
        else:
            begins = opens + ("{" if first == ["{"] else "")
            for start, end, text in scanner.inner:
                if seg.start <= start and end <= seg.end:
                    found.extend(_inside(text))
            found.append(replace(part, opens=begins, closes=_brackets(")", gap)))
        joint, opens, apart = behind, _brackets("(", gap), bool(_APART.search(gap))
    return found


def _inside(text: str) -> list[Part]:
    """The commands of one ``$( … )``, as the group they are."""
    found = [replace(part, depth=part.depth + 1) for part in parts(text) or ()]
    if not found:
        return []
    first = next(k for k, part in enumerate(found) if part.depth == 1)
    found[first] = replace(found[first], opens="(" + found[first].opens)
    found[-1] = replace(found[-1], closes=found[-1].closes + ")")
    return found


def _between(scanner: Scanner, start: int, end: int) -> str:
    """The line from *start* to *end*, without the texts it feeds its commands: a
    bracket in a script is the script's."""
    kept: list[str] = []
    for begins, ends in scanner.fed:
        if start <= begins and ends <= end:
            kept.append(scanner.text[start:begins])
            start = ends
    return "".join((*kept, scanner.text[start:end]))


def _brackets(bracket: str, gap: str) -> str:
    """Every *bracket* that stands between two commands, comments aside."""
    return bracket * re.sub(r"#[^\n]*", "", gap).count(bracket)


def _redirects(seg: Seg) -> bool:
    return all(_REDIRECT.match(word) for word in seg.raw_words()[:1])


def every_part(command: str) -> list[Part] | None:
    """Every command *command* can run, those inside ``$( … )`` and ``sh -c`` too."""
    scanner = _scanned(command)
    return [_part(seg, "") for seg in scanner.segs] if scanner.complete else None


def _in_plain_words(command: str) -> str:
    """*command* without the signs the scanner stops at, which run nothing: a sum and
    ``[[ … ]]`` as the ``[ … ]`` it is, ``$'\\n'`` as ``'\\n'``, and ``>|`` as ``>``."""

    def total(found: re.Match[str]) -> str:
        sign, sum_ = (found.group(1) or "").strip(), found.group(2)
        if _COMMAND.search(sum_):
            return found.group()
        if sign == "for":
            return "for _"
        if sign and (name := _ONE_NAME.fullmatch(sum_)):
            return f"${name.group(1)}"
        if up := _COUNTS_UP.fullmatch(sum_):  # more than 0: `fail=$((fail + 1))`
            return "1" if sign else f"{up.group(1) or up.group(2)}=1"
        if not sign and (name := _NOT_ZERO.fullmatch(sum_)):
            return f"[ ${name.group(1)} -ne 0 ]"
        return "$_" if sign else "[ _ ]"

    def test(found: re.Match[str]) -> str:
        said = found.group(1)
        return found.group() if _HOLDS_ONE.search(said) else f"[{_SIGNS.sub(' ', said)}]"

    plain = _TEST.sub(test, _SUM.sub(total, command)).replace("$'", "'")
    return _OVERWRITE.sub(lambda found: found.group(1) or "> ", plain)


def _scanned(command: str) -> Scanner:
    dialect = host_dialects()[-1]
    if dialect == "posix":
        command = _in_plain_words(command)
    scanner = Scanner(command, dialect, 0)
    scanner.run()
    if not scanner.complete and dialect == "posix" and _LIST.search(command):
        scanner = Scanner(_LIST.sub(r"\1=_", command), dialect, 0)
        scanner.run()
    return scanner


def as_bash(command: str) -> str:
    """*command*, which bash ran, for the readers here: ``&> file`` takes both streams there,
    as ``>& file`` does. In a plain ``sh``, as a container may have, it leaves the command
    running, and that is how a line is read of which nobody knows what ran it. So is the text
    of a heredoc, which another program gets: ``sh <<'EOF'``."""
    read, at = [], 0
    for begins, ends in [*_heredocs(command), (len(command), len(command))]:
        own = command[at:begins]
        read += [_BOTH_STREAMS.sub(lambda f: f[1] or (">> " if f[2] else ">& "), own)]
        read += [command[begins:ends]]
        at = ends
    return "".join(read)


def _heredocs(command: str) -> Iterator[tuple[int, int]]:
    """Where the texts of the heredocs of *command* begin and end."""
    at = 0
    while (feeds := _FEEDS.search(command, at)) and (line := command.find("\n", feeds.end())) >= 0:
        ends = line + 1
        for one in _FEEDS.finditer(command, feeds.start(), line):
            closing = re.compile(rf"^\t*{re.escape(one[2] or one[3])}$", re.M).search(command, ends)
            ends = closing.end() if closing is not None else len(command)
        yield line + 1, ends
        at = ends


def leaves_a_list_out(command: str) -> bool:
    """Whether *command* sets an array, whose words are in none of its :func:`parts`:
    ``A=(rm -rf /etc); "${A[@]}"``."""
    found = host_dialects()[-1] == "posix" and _LIST.search(command) is not None
    return found and _scanned(command).text != _in_plain_words(command)


def _holds(outer: Seg, inner: Seg) -> bool:
    return (
        not outer.foreign
        and outer is not inner
        and outer.start <= inner.start
        and inner.end <= outer.end
    )


def _joint(gap: str) -> Joint:
    found = _JOINT.match(gap)
    sign = found.group(1) if found is not None else ""
    if sign == "&" and host_dialects()[-1] == "cmd":
        return ";"  # cmd's `&` runs the next command when this one has ended
    return sign or ";"  # type: ignore[return-value]


def _part(seg: Seg, joint: Joint, *, background: bool = False) -> Part:
    posix = host_dialects()[-1] == "posix"
    words, targets, feeds = _without_redirects(seg.raw_words(), posix)
    start = peel_all(words)
    ran = words[start:]
    if not ran and any(word.startswith("-") for word in words):
        ran = words  # `sudo -s`, `env -S "rm a"`: the options say what runs
    # `command -v node` asks where node is; `command node` runs it.
    asks = words[:1] == ["command"] and words[1:2] in (["-v"], ["-V"])
    return Part(
        words=tuple(words if asks else ran),
        joint=joint,
        targets=tuple(targets),
        condition=not _CONDITIONS.isdisjoint(words[:start]),
        background=background,
        fed=tuple(seg.bodies),
        stdin=_fed_text(feeds, seg.bodies),
        source=unquote(feeds[-1][1], posix) if feeds and feeds[-1][0] == "<" else "",
        led=tuple(words[:start]),
        sources=tuple(unquote(word, posix) for sign, word in feeds if sign == "<"),
        in_text=_run_in_text(feeds, seg.bodies),
    )


def _run_in_text(feeds: Sequence[tuple[str, str]], bodies: Sequence[str]) -> tuple[str, ...]:
    """The commands in the *bodies* that the shell reads before it hands them over: those of
    a ``<<EOF`` without quotes."""
    ends = [word for sign, word in feeds if sign in ("<<", "<<-")]
    found: list[str] = []
    for end, body in zip(ends, bodies, strict=False):
        if any(mark in end for mark in "'\"\\") or not ("$(" in body or "`" in body):
            continue
        reader = Scanner(body, "posix", 1)
        reader.run_body()
        found += [text for _, _, text in reader.inner]
    return tuple(found)


def _without_redirects(
    raw: list[str], posix: bool
) -> tuple[list[str], list[str], list[tuple[str, str]]]:
    """*raw* without its redirects and quotes, the files the redirects write, and the sign
    and the word of those that feed it."""
    words: list[str] = []
    targets: list[str] = []
    feeds: list[tuple[str, str]] = []
    sign = ""  # of a redirect whose target comes next
    for piece in (piece for word in raw for piece in _cut(word, posix)):
        redirect = _REDIRECT.match(piece)
        if redirect is None and not sign:
            words += [unquote(word, posix) for word in _expanded(piece, posix)]
            continue
        target = piece
        if redirect is not None:
            sign, target = redirect.groups()
        if target:
            feeds += [(sign, target)] if sign.startswith("<") else []
            target = unquote(target, posix)
            targets += [target] if _to_a_file(sign, target) else []
            sign = ""
    return words, targets, feeds


def _expanded(word: str, posix: bool) -> list[str]:
    """The words bash makes of *word* (TD-5579): ``{/etc,/usr}`` is two. A quoted brace
    or comma is text."""
    if not posix or "{" not in word:
        return [word]
    i = 0
    while i < len(word):
        ends = _past_quotes(word, i, posix)
        if ends and not {"{", ",", "}"}.isdisjoint(word[i:ends]):
            return [word]
        i = ends or i + 1
    return brace_words(word) or [word]


#: What the shell puts in for a name, or for the last exit code, in a text it reads first.
_PUT_IN = re.compile(r"\\([$`\\])|\$(?:(\?)|\{PIPESTATUS\[0\]\}|\{?([A-Za-z_]\w*)\}?)")


def _fed_text(feeds: Sequence[tuple[str, str]], bodies: Sequence[str]) -> str:
    """What the last of *feeds* gives the program to read; "" for a file.

    The body of ``<<EOF`` without quotes is read by the shell that starts the program:
    a ``$?`` in it is the code of what ran before, and a name that only the text itself
    sets is empty, so ``exit $?`` there is ``exit 0``.
    """
    sign, word = feeds[-1] if feeds else ("", "")
    if sign == "<<<":
        return unquote(word, True)
    if sign not in ("<<", "<<-") or not bodies:
        return ""
    text = bodies[-1].rpartition("\n")[0]  # its closing line comes with it
    if any(mark in word for mark in "'\"\\"):
        return text
    own = set(re.findall(r"(?<![\w$])([A-Za-z_]\w*)=", text))

    def put(found: re.Match[str]) -> str:
        escaped, _, name = found.groups()
        if escaped or name:
            return escaped or ("$_" if name in own else found.group())
        return "0"

    return _PUT_IN.sub(put, text)


def _to_a_file(sign: str, target: str) -> bool:
    if ">" not in sign or _NOWHERE.match(target):
        return False
    return not (sign.endswith("&") and _DESCRIPTOR.match(target))  # `2>&1`


def _past_quotes(word: str, i: int, posix: bool) -> int:
    """Where the quoted text or the escape that begins at *i* ends, 0 when none does.

    ``$( … )`` within double quotes begins quotes of its own (TD-5551):
    ``"last: $(git log --format="%h > %s")"`` is one text.
    """
    found = _QUOTED[posix].match(word, i)
    if found is None or not posix or word[i] != '"':
        return found.end() if found is not None else 0
    i += 1
    while i < len(word) and word[i] != '"':
        if word.startswith("$(", i):
            i = _past_bracket(word, i + 2)
        elif word[i] in "\\`":
            i = _past_quotes(word, i, posix) or i + 1
        else:
            i += 1
    return min(i + 1, len(word))


def _past_bracket(word: str, i: int) -> int:
    """Where the ``$( … )`` whose commands begin at *i* ends."""
    depth = 1
    while i < len(word) and depth:
        if quoted := _past_quotes(word, i, True):
            i = quoted
        else:
            depth, i = depth + (word[i] == "(") - (word[i] == ")"), i + 1
    return i


def _cut(word: str, posix: bool) -> list[str]:
    """*word* cut at its redirects, which need no space: ``hi>f`` is ``hi`` and ``>f``."""
    pieces: list[str] = []
    start = i = depth = 0
    while i < len(word):
        if quoted := _past_quotes(word, i, posix):
            i = quoted
        elif word.startswith(("$(", "${", "<(", ">("), i):
            depth, i = depth + 1, i + 2
        elif depth:  # inside `$( … )`, whose commands are parts of their own
            depth, i = depth + (word[i] in "({") - (word[i] in ")}"), i + 1
        elif operator := _OPERATOR.match(word, i):
            if not word[start:i].isdigit():
                pieces.append(word[start:i])
                start = i
            i = operator.end()
        else:
            i += 1
    return [piece for piece in (*pieces, word[start:]) if piece]
