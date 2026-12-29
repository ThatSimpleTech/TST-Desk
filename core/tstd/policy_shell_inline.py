"""Scripts that stand in the command line itself, beside a shell's ``-c`` (TD-5608).

``echo 'git push' | bash`` runs ``git push`` as surely as ``bash -c 'git push'`` does, and so
do ``bash <(echo 'git push')``, ``ssh host 'git push'``, ``docker exec web git push``,
``su -c`` and ``python -c "os.system('git push')"``. The person's ``ask`` and ``never`` rules
see these too, and nothing else does: no ``auto`` rule, no list of dangerous commands.

Only text that is in the line is read. What a file, the network, a variable or another
program (``sed``, ``base64 -d``) brings in can't be told from the line, so it stays unread.
"""

from __future__ import annotations

import itertools
import re
import shlex
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Sequence

from .policy_shell_call import FED, SHELLS, shell_call
from .policy_shell_container import started_in_container
from .policy_shell_printed import Command, said_in, walk
from .policy_shell_python import PYTHON, python_call, started_by
from .policy_shell_rough import lines_of
from .policy_shell_scan import Scanner
from .policy_shell_words import OTHER_SHELL, Opts, behind_options, program_name

#: A script, and the texts that a shell in it would read as its own.
Script = tuple[str, tuple[str, ...]]

_MAX_NAMED = 16  # shells looked at among the words of one command
#: They show or look for the words they are given, and run none of them.
_WORDS_ONLY = frozenset(
    {"echo", "printf", "print", "grep", "egrep", "fgrep", "rg", "ag", "ack", "git", "man", "which"}
    | {"type", "whatis", "test", "[", "[[", "alias", "export", "declare", "local", "read", "set"}
)
#: They hand on what they are fed to the program that they run.
_HANDS_ON = frozenset(
    {"docker", "podman", "nerdctl", "docker-compose", "podman-compose", "kubectl", "oc", "lxc"}
    | {"systemd-run", "unshare", "chroot", "nsenter", "firejail", "bwrap", "fakeroot", "setpriv"}
    | {"runuser", "uv", "poetry", "pipenv", "wsl"}
)
_SSH = Opts(short_value="BDEFIJLOPQRSWbceilmopw")
_TMUX = Opts(short_value="LSfT")
_TMUX_RUNS = {
    **dict.fromkeys(("new-session", "new", "new-window", "neww"), Opts(short_value="Fcefnstxy")),
    **dict.fromkeys(("split-window", "splitw"), Opts(short_value="Fcelpt")),
    **dict.fromkeys(("respawn-pane", "respawnp", "respawn-window", "respawnw"), Opts("cet")),
    **dict.fromkeys(("run-shell", "run"), Opts(short_value="cdt")),
}


def scripts_in(scanner: Scanner, fed: tuple[str, ...] = ()) -> Iterator[Script]:
    """The scripts that the commands of *scanner* run. *fed*: what they can read."""
    for line in lines_of(scanner):
        for command in walk(line, fed)[0]:
            yield from _scripts_of(command)


def _scripts_of(command: Command, *, carried: bool = False) -> Iterator[Script]:
    """The scripts that the line gives *command* to run. *carried*: it is run by another
    program (``docker exec web bash -c '…'``), so nobody has read its ``-c`` yet."""
    name, args, raw, fed = command.name, command.args, command.raw, command.fed
    if name in SHELLS or OTHER_SHELL.fullmatch(name):
        call, written = shell_call(name, args), shell_call(name, raw)
        if call.script is not None:
            yield from ((call.script, fed),) if carried else ()
            yield from _each(said_in(written.script or ""), fed)
        elif written.operands[:1] and written.operands[0].startswith("<("):
            yield from _each(said_in(written.operands[0]), fed)
        if call.reads_its_script:
            yield from _each(fed)
    elif name == "eval":
        yield from _each((text for word in raw for text in said_in(word)), fed)
    elif name in ("source", ".") and args:
        yield from _each(said_in(raw[0]), fed)
        yield from _each(fed if args[0] in FED else ())
    elif PYTHON.fullmatch(name):
        yield from _each(_started_by_python(command))
    elif name in _READERS:
        yield from _READERS[name](command)
    if not carried and name not in _WORDS_ONLY:
        yield from _carried(command)


def _each(texts: Iterable[str], fed: tuple[str, ...] = ()) -> Iterator[Script]:
    return ((text, fed) for text in texts)


def _carried(command: Command) -> Iterator[Script]:
    """The scripts of the shells and Pythons among the words of a program that runs them."""
    if command.name in SHELLS or PYTHON.fullmatch(command.name):
        return
    fed = command.fed if command.name in _HANDS_ON else ()
    named = ((at, program_name(word)) for at, word in enumerate(command.args))
    runs = ((at, name) for at, name in named if _runs_a_script(name))
    for at, name in itertools.islice(runs, _MAX_NAMED):
        words, raw = command.args[at + 1 :], command.raw[at + 1 :]
        yield from _scripts_of(Command(name, words, raw, fed), carried=True)


def _runs_a_script(name: str) -> bool:
    return bool(name in SHELLS or name == "su" or PYTHON.fullmatch(name))


def _started_by_python(command: Command) -> Iterator[str]:
    source, operand = python_call(command.args)
    if source is not None:
        written, _ = python_call(command.raw)
        yield from started_by(source)
        for text in said_in(written or ""):
            yield from started_by(text)
    elif operand is None or operand in FED:
        for text in command.fed:
            yield from started_by(text)
    elif operand.startswith("<("):
        for text in said_in(operand):
            yield from started_by(text)


def _values(
    args: Sequence[str], letter: str, names: Sequence[str], valued: str, *, anywhere: bool = True
) -> list[str]:
    """The values of the option *letter* or one of *names* among *args*. *valued*: the letters
    of the others that take one. *anywhere*: behind the operands too."""
    found: list[str] = []
    left = deque(args)
    while left:
        word = left.popleft()
        if word == "--":
            break
        if word.startswith("--"):
            name, sign, value = word[2:].partition("=")
            if name in names and (sign or left):
                found.append(value if sign else left.popleft())
        elif word[:1] != "-" or word == "-":
            if not anywhere:
                break
        else:
            for at, sign in enumerate(word[1:], start=2):
                if sign == letter or sign in valued:
                    value = word[at:] or (left.popleft() if left else "")
                    found += [value.removeprefix("=")] if sign == letter else []
                    break
    return found


def _ssh(command: Command) -> Iterator[Script]:
    """It joins its words to one line, which a shell over there runs."""
    words = ["ssh", *command.args]
    host = behind_options(words, 0, _SSH)
    at = behind_options(words, host, _SSH) if host < len(words) else host
    remote = " ".join(words[at:])
    yield from ((remote, command.fed),) if remote else _each(command.fed)


def _sshpass(command: Command) -> Iterator[Script]:
    at = next((at for at, word in enumerate(command.args) if program_name(word) == "ssh"), None)
    if at is not None:
        yield from _ssh(Command("ssh", command.args[at + 1 :], command.raw[at + 1 :], command.fed))


def _su(command: Command) -> Iterator[Script]:
    if command.name == "runuser" and _values(command.args, "u", ("user",), "cgGsw"):
        return  # it runs the words that follow, no script
    given = _values(command.args, "c", ("command", "session-command"), "gGsw")
    yield from _each(given or command.fed, command.fed if given else ())


def _script(command: Command) -> Iterator[Script]:
    yield from _each(_values(command.args, "c", ("command",), "BEIOTmo"), command.fed)


def _npx(command: Command) -> Iterator[Script]:
    args = command.args
    if command.name == "npm":
        at = next((at for at, word in enumerate(args) if word[:1] != "-"), len(args))
        if args[at : at + 1] not in (("exec",), ("x",)):
            return
        args = args[at + 1 :]
    yield from _each(_values(args, "c", ("call",), "pw", anywhere=False), command.fed)


def _container(command: Command) -> Iterator[Script]:
    """``docker exec web curl x`` runs ``curl x``. Of the commands that aren't read so, as
    ``docker create``, only a shell counts: ``--entrypoint sh image -c '…'`` here, any other is
    among its words."""
    args = command.args
    if started := started_in_container(command.name, args):
        yield shlex.join(started), command.fed
        return
    at = next((at for at, word in enumerate(args) if word.startswith("--entrypoint")), None)
    if at is None:
        return
    runs = args[at].partition("=")[2] or "".join(args[at + 1 : at + 2])
    if program_name(runs) in SHELLS:
        behind = itertools.dropwhile(lambda word: not re.fullmatch(r"-[a-z]*c", word), args[at:])
        yield from _each(list(behind)[1:2])


def _tmux(command: Command) -> Iterator[Script]:
    words = ["tmux", *command.args]
    at = behind_options(words, 0, _TMUX)
    left = words[at:]
    while left:
        one = list(itertools.takewhile(lambda word: word != ";", left))
        left = left[len(one) + 1 :]
        if one and one[0] in _TMUX_RUNS:
            given = one[behind_options(one, 0, _TMUX_RUNS[one[0]]) :]
            yield from _each(given if len(given) == 1 else [shlex.join(given)] if given else [])


def _at(command: Command) -> Iterator[Script]:
    yield from _each(() if _values(command.args, "f", ("file",), "qt") else command.fed)


def _make(command: Command) -> Iterator[Script]:
    """The recipes of ``make -f -``."""
    named = _values(command.args, "f", ("file", "makefile"), "CIWo")
    for text in command.fed if FED.intersection(named) else ():
        recipes = (line[1:] for line in text.split("\n") if line[:1] == "\t")
        yield from _each(line.lstrip("@+- \t").replace("$$", "$") for line in recipes)


_READERS: dict[str, Callable[[Command], Iterator[Script]]] = {
    "ssh": _ssh,
    "autossh": _ssh,
    "sshpass": _sshpass,
    "su": _su,
    "runuser": _su,
    "script": _script,
    "npx": _npx,
    "npm": _npx,
    "docker": _container,
    "docker-compose": _container,
    "podman": _container,
    "kubectl": _container,
    "tmux": _tmux,
    "at": _at,
    "batch": _at,
    "make": _make,
    "gmake": _make,
}
