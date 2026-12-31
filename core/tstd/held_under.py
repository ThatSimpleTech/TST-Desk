"""Whether a shell command starts something that already waits for the user's yes (TD-5593).

With "Ask me once, at the end", a held script or program must not run by being started out of
another program (``python3 -c "subprocess.run(['./x.sh'])"``, ``bash -c``, ``sh x.sh``, ``env``,
``xargs``), even where a rule allows the outer program (``python3 *``). Only what is currently
held is covered; after Allow or No, nothing of it remains.

Scripts match by their resolved path on disk (``./x.sh``, ``sh x.sh``, a symlink, an absolute
path). Programs on ``PATH`` match by name and first argument word (``git push``, not every
``git``). Reading a held script (``cat x.sh``, ``open('x.sh').read()``) stays free.
"""

from __future__ import annotations

import functools
import os
import re
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from .policy_shell import _MAX_GIVEN, _fed_to_shell, host_dialects
from .policy_shell_call import FED, SHELLS, shell_call
from .policy_shell_inline import scripts_in
from .policy_shell_python import PYTHON, python_call, python_module
from .policy_shell_scan import Dialect, Scanner, Seg
from .policy_shell_words import (
    _DENY_WRAPPERS,
    _LINE_RUNNERS,
    _REDIRECT,
    OTHER_SHELL,
    _peel_once,
    basename,
    given_commands,
    past_git_options,
    program_name,
    unquote,
)

#: Shell builtins that only steer the shell itself, not a held program to match on PATH.
_SHELL_CONTROL = frozenset(
    {"break", "cd", "continue", "declare", "exit", "export", "local", "readonly", "return"}
    | {"set", "shift", "typeset", "unset", "true", "false", ":"}
)
#: Interpreters that run a script file given as their first non-option word.
_SCRIPT_RUNNERS = frozenset({"node", "perl", "ruby", "php", "lua", "rscript"})
#: Per-runner options: inline-eval flags, valued flags, and preload-script flags.
_RUNNER_INLINE: dict[str, frozenset[str]] = {
    "node": frozenset({"-e", "--eval", "-p", "--print"}),
    "perl": frozenset({"-e", "-E"}),
    "ruby": frozenset({"-e"}),
    "php": frozenset({"-r", "-R", "-B", "-E", "-F"}),
    "lua": frozenset({"-e"}),
    "rscript": frozenset({"-e"}),
}
_RUNNER_PRELOAD: dict[str, frozenset[str]] = {
    "node": frozenset({"-r", "--require", "--import"}),
    "ruby": frozenset({"-r"}),
    "php": frozenset({"-f", "--file"}),
}
_RUNNER_VALUED: dict[str, frozenset[str]] = {
    "node": frozenset(
        {
            "-C",
            "--conditions",
            "--loader",
            "--env-file",
            "--redirect-warnings",
            "--diagnostic-dir",
            "--heap-prof-dir",
            "--cpu-prof-dir",
            "--title",
            "--max-old-space-size",
            "--input-type",
        }
    ),
    "perl": frozenset({"-I", "-M", "-m"}),
    "ruby": frozenset({"-I", "-C", "-E", "-K", "-F", "-W"}),
    "php": frozenset({"-c", "-d", "-z"}),
    "lua": frozenset({"-l"}),
    "rscript": frozenset({"--default-packages"}),
}
#: Stdin redirection (``< file``, ``0< file``, ``<> file``) — excludes ``<<``, ``<<<``, ``<&``.
_STDIN_REDIRECT = re.compile(r"^0?(?:<>|<)(?![<&])(.*)$", re.S)
#: Literal path for a ``cd`` whose folder can be resolved without running the shell.
_DYNAMIC = re.compile(r"[$`*?\[~]")


@dataclass(frozen=True)
class ScriptTarget:
    """A script file, by its resolved path on disk."""

    path: str


@dataclass(frozen=True)
class ProgramTarget:
    """A program on ``PATH`` with its first argument word (``git push``, ``bank-rate EUR``)."""

    name: str
    first: str


Target = ScriptTarget | ProgramTarget


@dataclass(frozen=True)
class Started:
    """One program or script that a command line visibly starts."""

    target: Target
    #: Started inside another program (``python3 -c``, ``bash -c``, ``env``, ``xargs``, ``$(…)``).
    nested: bool
    #: Started as the script operand of a shell or interpreter (``sh x.sh``, ``python3 x.py``).
    via_runner: bool
    #: Program word that invokes it (``./x.sh``, ``sh``, ``git``).
    head: str
    #: Script path word as written, when ``target`` is a :class:`ScriptTarget`.
    script_arg: str
    #: Command segment text, so free parts of a held ``&&`` chain can be told from asking parts.
    text: str


@dataclass(frozen=True)
class _RawStarted:
    """Parsed command target prior to resolving ``cwd`` and symlinks."""

    kind: str  # "script" | "path" | "program"
    cd_steps: tuple[str, ...]
    arg: str
    name: str
    first: str
    is_wrapper: bool
    nested: bool
    via_runner: bool
    head: str
    script_arg: str
    text: str


@functools.lru_cache(maxsize=1024)
def _scan_raw(command: str, dialects: tuple[Dialect, ...]) -> tuple[_RawStarted, ...]:
    found: list[_RawStarted] = []
    for dialect in dialects:
        scanner = Scanner(command, dialect, 0)
        scanner.run()
        _Reader(found).walk(scanner, dialect, 0, ())
    return tuple(found)


def started_in(
    command: str, cwd: str, dialects: tuple[Dialect, ...] | None = None
) -> list[Started]:
    """Every script or program that *command* visibly starts from *cwd*."""
    raw = _scan_raw(command, dialects or host_dialects())
    if not raw:
        return []
    path_env = os.environ.get("PATH", "")
    out: list[Started] = []
    for item in raw:
        cur = cwd
        for step in item.cd_steps:
            cur = step if os.path.isabs(step) else os.path.normpath(os.path.join(cur, step))
        if item.kind == "script":
            out.append(
                Started(
                    ScriptTarget(_resolve(cur, item.arg)),
                    nested=item.nested,
                    via_runner=item.via_runner,
                    head=item.head,
                    script_arg=item.script_arg,
                    text=item.text,
                )
            )
        elif item.kind == "py_module":
            resolved = _resolve_py_module(cur, item.arg)
            if resolved is not None:
                out.append(
                    Started(
                        ScriptTarget(resolved),
                        nested=item.nested,
                        via_runner=True,
                        head=item.head,
                        script_arg=item.script_arg,
                        text=item.text,
                    )
                )
        elif item.kind == "path":
            real = _resolve(cur, item.arg)
            which = _which_realpath(item.name, path_env)
            if which is not None and which == real:
                if item.is_wrapper:
                    continue
                out.append(
                    Started(
                        ProgramTarget(item.name, item.first),
                        nested=item.nested,
                        via_runner=False,
                        head=item.head,
                        script_arg="",
                        text=item.text,
                    )
                )
            else:
                out.append(
                    Started(
                        ScriptTarget(real),
                        nested=item.nested,
                        via_runner=False,
                        head=item.head,
                        script_arg=item.script_arg,
                        text=item.text,
                    )
                )
        else:
            out.append(
                Started(
                    ProgramTarget(item.name, item.first),
                    nested=item.nested,
                    via_runner=False,
                    head=item.head,
                    script_arg="",
                    text=item.text,
                )
            )
    return out


class _Reader:
    """Walks a command line through the same hidden-command reader that ``never``/``ask`` use."""

    def __init__(self, out: list[_RawStarted]) -> None:
        self._out = out
        self._seen: dict[tuple[str, tuple[str, ...]], int] = {}

    def walk(
        self,
        scanner: Scanner,
        dialect: Dialect,
        depth: int,
        cd_steps: tuple[str, ...],
        fed: tuple[str, ...] = (),
    ) -> None:
        posix = dialect == "posix"
        own = [seg for seg in scanner.segs if not seg.foreign]
        outer_spans = _outer_spans(own)
        cur = cd_steps
        for seg in sorted(scanner.segs, key=lambda s: (s.start, -s.end)):
            in_sub = not seg.foreign and any(a < seg.start and seg.end <= b for a, b in outer_spans)
            nested = depth > 0 or seg.foreign or in_sub
            words = [unquote(w, posix) for w in seg.raw_words()]
            if not nested and (moved := _cd_target(words)) is not None:
                cur = (moved,) if os.path.isabs(moved) else (*cur, moved)
            self._record(seg, words, cur, nested=nested)
            if posix and depth < _MAX_GIVEN:
                for script in (*given_commands(words), *_fed_to_shell(words, seg.bodies)):
                    self._inner(script, depth + 1, cur)
        if posix and depth < _MAX_GIVEN:
            for script, own_fed in scripts_in(scanner, fed):
                if self._seen.get((script, own_fed), _MAX_GIVEN + 1) > depth + 1:
                    self._seen[script, own_fed] = depth + 1
                    self._inner(script, depth + 1, cur, own_fed)

    def _inner(
        self, script: str, depth: int, cd_steps: tuple[str, ...], fed: tuple[str, ...] = ()
    ) -> None:
        inner = Scanner(script, "posix", depth)
        inner.run()
        self.walk(inner, "posix", depth, cd_steps, fed)

    def _record(
        self, seg: Seg, words: list[str], cd_steps: tuple[str, ...], *, nested: bool
    ) -> None:
        k, peeled_wrapper = _peel_tracking(words)
        if k >= len(words):
            return
        raw_head = words[k]
        name = program_name(raw_head)
        args = _strip_redirects(words[k + 1 :])
        stdin_file = _stdin_redirect(words[k + 1 :]) or (
            None if peeled_wrapper else _stdin_redirect(words[:k])
        )
        is_nested = nested or peeled_wrapper
        text = " ".join(words[k:]) if peeled_wrapper else seg.text

        if name in SHELLS or OTHER_SHELL.fullmatch(name):
            call = shell_call(name, args)
            operand: str | None = None
            if (
                call.script is None
                and call.operands
                and call.operands[0] not in FED
                and not call.operands[0].startswith("<(")
            ):
                operand = call.operands[0]
            elif call.script is None and not call.operands and stdin_file is not None:
                operand = stdin_file
            if operand is not None:
                self._out.append(
                    _RawStarted(
                        kind="script",
                        cd_steps=cd_steps,
                        arg=operand,
                        name=name,
                        first="",
                        is_wrapper=False,
                        nested=is_nested,
                        via_runner=True,
                        head=name,
                        script_arg=operand,
                        text=text,
                    )
                )
            return

        if name in ("source", "."):
            if args and args[0] not in FED and not args[0].startswith("<("):
                self._out.append(
                    _RawStarted(
                        kind="script",
                        cd_steps=cd_steps,
                        arg=args[0],
                        name=name,
                        first="",
                        is_wrapper=False,
                        nested=is_nested,
                        via_runner=True,
                        head=name,
                        script_arg=args[0],
                        text=text,
                    )
                )
            return

        if PYTHON.fullmatch(name):
            py_inline, py_file = python_call(args)
            if py_file and py_file not in FED and not py_file.startswith("<("):
                self._out.append(
                    _RawStarted(
                        kind="script",
                        cd_steps=cd_steps,
                        arg=py_file,
                        name=name,
                        first="",
                        is_wrapper=False,
                        nested=is_nested,
                        via_runner=True,
                        head=name,
                        script_arg=py_file,
                        text=text,
                    )
                )
            elif py_inline is None and (mod := python_module(args)):
                self._out.append(
                    _RawStarted(
                        kind="py_module",
                        cd_steps=cd_steps,
                        arg=mod,
                        name=name,
                        first="",
                        is_wrapper=False,
                        nested=is_nested,
                        via_runner=True,
                        head=name,
                        script_arg=mod,
                        text=text,
                    )
                )
            elif py_inline is None and not py_file and stdin_file is not None:
                self._out.append(
                    _RawStarted(
                        kind="script",
                        cd_steps=cd_steps,
                        arg=stdin_file,
                        name=name,
                        first="",
                        is_wrapper=False,
                        nested=is_nested,
                        via_runner=True,
                        head=name,
                        script_arg=stdin_file,
                        text=text,
                    )
                )
            return

        if name in _SCRIPT_RUNNERS:
            scripts, has_inline = _runner_scripts(name, args)
            if not scripts and not has_inline and stdin_file is not None:
                scripts = [stdin_file]
            for script_arg in scripts:
                self._out.append(
                    _RawStarted(
                        kind="script",
                        cd_steps=cd_steps,
                        arg=script_arg,
                        name=name,
                        first="",
                        is_wrapper=False,
                        nested=is_nested,
                        via_runner=True,
                        head=name,
                        script_arg=script_arg,
                        text=text,
                    )
                )
            return

        if "/" in raw_head or (sys.platform == "win32" and "\\" in raw_head):
            is_wrapper = (
                name in _DENY_WRAPPERS or name in _LINE_RUNNERS or bool(given_commands(words))
            )
            self._out.append(
                _RawStarted(
                    kind="path",
                    cd_steps=cd_steps,
                    arg=raw_head,
                    name=name,
                    first=_first_arg(name, args),
                    is_wrapper=is_wrapper,
                    nested=is_nested,
                    via_runner=False,
                    head=raw_head,
                    script_arg=raw_head,
                    text=text,
                )
            )
            return

        if (
            not name
            or name in _SHELL_CONTROL
            or name in _DENY_WRAPPERS
            or name in _LINE_RUNNERS
            or given_commands(words)
        ):
            return

        self._out.append(
            _RawStarted(
                kind="program",
                cd_steps=cd_steps,
                arg="",
                name=name,
                first=_first_arg(name, args),
                is_wrapper=False,
                nested=is_nested,
                via_runner=False,
                head=raw_head,
                script_arg="",
                text=text,
            )
        )


def matches_held(
    candidate: Sequence[Started],
    held: Sequence[tuple[str, Sequence[Started]]],
) -> list[str]:
    """The held command names that *candidate* visibly starts under another name.

    *held* pairs each currently held command string with the targets that actually asked in it.
    """
    matched: list[str] = []
    seen: set[str] = set()
    for c in candidate:
        for label, targets in held:
            if label in seen:
                continue
            if any(_joins(c, h) for h in targets):
                seen.add(label)
                matched.append(label)
    return matched


def _joins(c: Started, h: Started) -> bool:
    if c.target != h.target:
        return False
    if c.nested:
        return True
    if isinstance(c.target, ScriptTarget):
        return (
            h.nested
            or c.via_runner != h.via_runner
            or c.head != h.head
            or c.script_arg != h.script_arg
        )
    return h.nested or c.head != h.head


def _peel_tracking(words: list[str]) -> tuple[int, bool]:
    k = 0
    peeled_wrapper = False
    while k < len(words):
        nxt = _peel_once(words, k)
        if nxt is None:
            break
        if basename(words[k]) in _DENY_WRAPPERS:
            peeled_wrapper = True
        k = nxt
    return k, peeled_wrapper


def _strip_redirects(words: Sequence[str]) -> list[str]:
    """Arguments without shell redirects (``2>/dev/null``, ``> out.txt``)."""
    out: list[str] = []
    i = 0
    while i < len(words):
        redirect = _REDIRECT.match(words[i])
        if redirect is not None:
            i += 1 if redirect.group(1) else 2
            continue
        out.append(words[i])
        i += 1
    return out


def _stdin_redirect(words: Sequence[str]) -> str | None:
    """Target file of a plain stdin redirection (``< file``, ``0< file``), or None."""
    i = 0
    while i < len(words):
        word = words[i]
        m = _STDIN_REDIRECT.match(word)
        if m is not None:
            target = m.group(1) or (words[i + 1] if i + 1 < len(words) else "")
            if (
                target
                and target not in FED
                and target != "/dev/null"
                and not target.startswith("<(")
            ):
                return target
            i += 1 if m.group(1) else 2
            continue
        redirect = _REDIRECT.match(word)
        if redirect is not None:
            i += 1 if redirect.group(1) else 2
            continue
        i += 1
    return None


def _runner_scripts(name: str, args: Sequence[str]) -> tuple[list[str], bool]:
    """Script files executed by a script runner in ``_SCRIPT_RUNNERS`` past its flags/``--``."""
    inline_flags = _RUNNER_INLINE.get(name, frozenset())
    preload_flags = _RUNNER_PRELOAD.get(name, frozenset())
    valued_flags = _RUNNER_VALUED.get(name, frozenset())
    scripts: list[str] = []
    has_inline = False
    i = 0
    while i < len(args):
        word = args[i]
        if word == "--":
            i += 1
            break
        if not word.startswith("-") or word == "-":
            break
        flag, eq, val = word.partition("=")
        if flag in inline_flags:
            has_inline = True
            i += 1 if eq else 2
            continue
        if flag in preload_flags:
            target = val if eq else (args[i + 1] if i + 1 < len(args) else "")
            if target and target not in FED and not target.startswith("<("):
                scripts.append(target)
            i += 1 if eq else 2
            continue
        if flag in valued_flags:
            i += 1 if eq else 2
            continue
        i += 1
    if not has_inline and i < len(args):
        operand = args[i]
        if operand and operand not in FED and not operand.startswith("<("):
            scripts.append(operand)
    return scripts, has_inline


def _resolve_py_module(cwd: str, module: str) -> str | None:
    """Resolve ``python -m mod`` against *cwd* when a local ``.py`` or package exists."""
    parts = [p for p in module.split(".") if p and p not in (".", "..")]
    if not parts:
        return None
    for candidate in (
        os.path.join(cwd, *parts) + ".py",
        os.path.join(cwd, *parts, "__main__.py"),
    ):
        if os.path.exists(candidate):
            return os.path.realpath(candidate)
    return None


def _first_arg(name: str, args: list[str]) -> str:
    if name == "git":
        rest = past_git_options(args)
        return rest[0] if rest else ""
    return args[0] if args else ""


def _resolve(cwd: str, path: str) -> str:
    joined = path if os.path.isabs(path) else os.path.join(cwd, path)
    return os.path.realpath(joined)


@functools.lru_cache(maxsize=256)
def _which_realpath(name: str, path_env: str) -> str | None:
    found = shutil.which(name, path=path_env)
    return os.path.realpath(found) if found else None


def _outer_spans(segs: Sequence[Seg]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for seg in sorted(segs, key=lambda s: (s.start, -s.end)):
        if not spans or seg.start >= spans[-1][1]:
            spans.append((seg.start, seg.end))
    return spans


def _cd_target(words: list[str]) -> str | None:
    k = 0
    while k < len(words) and words[k] in ("builtin", "command"):
        k += 1
    if k >= len(words) or words[k] != "cd":
        return None
    rest = [w for w in words[k + 1 :] if w not in ("-L", "-P", "--")]
    if len(rest) != 1 or not rest[0] or rest[0] == "-" or _DYNAMIC.search(rest[0]):
        return None
    return rest[0]
