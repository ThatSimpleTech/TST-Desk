"""The programs that a Python script in a command line starts by name (TD-5608).

``python -c "import os; os.system('git push')"`` runs ``git push``, and a ``never`` rule for
that has to see it. Only what the script names itself is read: a call of ``os.system``,
``subprocess.run`` and their like whose words stand there, or in a name that was given them
just before. What is worked out while it runs is not. Nothing here runs Python.
"""

from __future__ import annotations

import ast
import contextlib
import re
import shlex
import warnings
from collections.abc import Sequence

PYTHON = re.compile(r"(?:python|pypy)[0-9.]*w?|py")
#: A script longer than this is not read.
_MAX_SOURCE = 200_000
#: So many nodes are looked at for one call, and for all of them.
_MAX_LOOKS, _MAX_ALL_LOOKS = 1_000, 100_000
#: They hand their text to a shell.
_LINES = frozenset(
    {"os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput"}
    | {"asyncio.create_subprocess_shell"}
)
#: They take a list of words, or with ``shell=True`` a line.
_WORDS = frozenset(
    f"subprocess.{name}" for name in ("run", "call", "check_call", "check_output", "Popen")
) | {"pty.spawn"}
#: ``os.execvp(file, words)`` and ``os.execlp(file, word, …)``; of ``spawn`` the mode comes first.
_EXEC = re.compile(r"os\.(?:exec([lv])p?e?|(spawn)([lv])p?e?|posix_spawnp?)")


def python_call(args: Sequence[str]) -> tuple[str | None, str | None]:
    """The source that ``-c`` gives Python, and the file it runs."""
    left = list(args)
    while left and left[0][:1] == "-" and left[0] != "-":
        option = left.pop(0)
        for at, letter in enumerate(option[1:], start=2):
            if letter == "c":
                return option[at:] or "".join(left[:1]), None
            if letter == "m" or option == "--":
                return None, "" if letter == "m" else "".join(left[:1])
            if letter in "WXQ":
                del left[: not option[at:]]
                break
            if letter == "-":
                break
    return None, left[0] if left else None


def python_module(args: Sequence[str]) -> str | None:
    """The module name that ``-m`` gives Python, or None."""
    left = list(args)
    while left and left[0][:1] == "-" and left[0] != "-":
        option = left.pop(0)
        for at, letter in enumerate(option[1:], start=2):
            if letter == "c" or option == "--":
                return None
            if letter == "m":
                return option[at:] or (left[0] if left else None)
            if letter in "WXQ":
                del left[: not option[at:]]
                break
            if letter == "-":
                break
    return None


def started_by(source: str) -> list[str]:
    """The command lines that *source* names, each as a shell would write it."""
    if len(source) > _MAX_SOURCE:
        return []
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # `"\d"` in somebody's script
            script = _Source(ast.parse(source))
        return script.lines()
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []


class _TooMuch(Exception):
    """What a call starts takes too long to look up."""


class _Source:
    """A script, with what its names stand for."""

    def __init__(self, tree: ast.AST) -> None:
        self._left = 0
        self._calls: list[ast.Call] = []
        #: ``sp`` for ``subprocess``, ``run`` for ``subprocess.run``.
        self._modules: dict[str, str] = {}
        #: Each value that a name was given, and where that ends.
        self._values: dict[str, list[tuple[tuple[int, int], ast.expr]]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                self._calls.append(node)
            elif isinstance(node, ast.Import):
                self._modules |= {one.asname: one.name for one in node.names if one.asname}
            elif isinstance(node, ast.ImportFrom):
                for one in node.names:
                    self._modules[one.asname or one.name] = f"{node.module}.{one.name}"
            elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                given = (_end(node), node.value)
                self._values.setdefault(node.targets[0].id, []).append(given)

    def lines(self) -> list[str]:
        found: list[str] = []
        looks = _MAX_ALL_LOOKS
        for call in self._calls:
            given = self._left = min(looks, _MAX_LOOKS)
            with contextlib.suppress(_TooMuch, RecursionError):
                found += self._started(call)
            looks -= given - self._left
        return found

    def _value(self, name: ast.Name) -> ast.expr | None:
        """What *name* was given last before this place, or anywhere."""
        given = self._values.get(name.id, [])
        before = [one for one in given if one[0] <= (name.lineno, name.col_offset)]
        return max(before or given, key=lambda one: one[0])[1] if given else None

    def _dotted(self, node: ast.expr) -> str:
        """``sp.run`` as ``subprocess.run``."""
        parts: list[str] = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(self._modules.get(node.id, node.id))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.args:
            parts.append(self._text(node.args[0]) or "" if node.func.id == "__import__" else "")
        return ".".join(reversed(parts))

    def _started(self, call: ast.Call) -> list[str]:
        name = self._dotted(call.func)
        options = {one.arg: one.value for one in call.keywords}
        args = list(call.args) or [one for key, one in options.items() if key in ("args", "cmd")]
        kind = _EXEC.fullmatch(name)
        if not args:
            return []
        if name in _LINES:
            return [line for line in [self._text(args[0])] if line]
        if name in _WORDS:
            shell = options.get("shell")
            by_shell = shell is not None and not (
                isinstance(shell, ast.Constant) and not shell.value
            )
            words = self._words(args[0]) or [self._text(args[0])]
            return [words[0]] if by_shell and words[0] else _line(words)
        if name == "asyncio.create_subprocess_exec":
            return _line([self._text(one) for one in args])
        if kind is None:
            return []
        args = args[1:] if kind[2] else args  # the mode of `spawn`
        if (kind[1] or kind[3]) == "l":
            return _line([self._text(one) for one in (*args[:1], *args[2:])])
        return _line([self._text(args[0]), *(self._words(args[1]) or [])[1:]]) if args[1:] else []

    def _words(self, node: ast.expr) -> list[str | None] | None:
        """The words of a list, or None when it is none."""
        self._look()
        if isinstance(node, ast.List | ast.Tuple):
            return [self._text(one) for one in node.elts]
        if isinstance(node, ast.Name):
            value = self._value(node)
            return None if value is None else self._words(value)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):  # `["git", "push"] + more`
            first = self._words(node.left)
            return None if first is None else first + (self._words(node.right) or [None])
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr != "split":
                return None
            by_shlex = self._dotted(node.func) == "shlex.split" and node.args
            text = self._text(node.args[0] if by_shlex else node.func.value)
            return None if text is None else list(text.split())
        return None

    def _text(self, node: ast.expr) -> str | None:
        """The text of *node*, with a ``?`` for each part that can't be told; None for no text."""
        self._look()
        if isinstance(node, ast.Constant):
            value = node.value
            value = value.decode("utf-8", "replace") if isinstance(value, bytes) else value
            return value if isinstance(value, str) else None
        if isinstance(node, ast.JoinedStr):
            return "".join(part or "?" for part in map(self._text, node.values))
        if isinstance(node, ast.FormattedValue):
            return self._text(node.value)
        if isinstance(node, ast.Name):
            given = self._value(node)
            return None if given is None else self._text(given)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add | ast.Mod):
            left = self._text(node.left)
            if left is None or isinstance(node.op, ast.Mod):
                return left
            return left + (self._text(node.right) or "?")
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):  # `cmd[0]`
            at, words = node.slice.value, self._words(node.value) or []
            return words[at] if isinstance(at, int) and 0 <= at < len(words) else None
        method = node.func if isinstance(node, ast.Call) else None
        if isinstance(method, ast.Attribute) and method.attr in ("format", "strip"):
            return self._text(method.value)
        return None

    def _look(self) -> None:
        """One more look at a node. Two names can stand for each other."""
        if not self._left:
            raise _TooMuch
        self._left -= 1


def _end(node: ast.stmt) -> tuple[int, int]:
    return node.end_lineno or node.lineno, node.end_col_offset or node.col_offset


def _line(words: Sequence[str | None]) -> list[str]:
    """*words* as one line, if the first one, the program, can be told."""
    return [shlex.join(word if word is not None else "?" for word in words)] if words[0] else []
