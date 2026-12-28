"""PyInstaller for the engine, with the parts of its code nobody reads left out (TD-5572).

    python scripts/pack_tstd.py <PyInstaller's own arguments>

A loaded module keeps its docstrings and, for every instruction, the columns
it came from. The packed engine has no use for either: nothing prints its
docstrings, and a traceback can only point into a source line where there is a
source file. Together they are a fifth of the memory its code takes.

- A docstring is left out as the module is compiled. A class keeps a one-letter
  one: ``dataclasses`` writes a longer text for a class that has none.
- ``PYTHONNODEBUGRANGES=1``, which ``build_sidecar.py`` sets for this process,
  leaves out the columns. Line numbers stay.

``assert`` statements stay as well, so this is not Python's ``-OO``.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Sequence
from pathlib import Path
from types import CodeType
from typing import Any

#: Packages whose docstrings are read at run time: the MCP server shows a tool's
#: docstring to the model as the tool's description.
SPEAKING = frozenset({"mcp", "mcp_types", "tst_cu_mcp"})

_BLOCKS = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def _is_text(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def without_docstrings(source: bytes, filename: str) -> CodeType:
    """*source* compiled as PyInstaller does it, its docstrings left out."""
    tree = ast.parse(source, filename)
    for node in ast.walk(tree):
        if not isinstance(node, _BLOCKS) or not node.body or not _is_text(node.body[0]):
            continue
        if isinstance(node, ast.ClassDef):
            first = node.body[0]
            assert isinstance(first, ast.Expr)
            first.value = ast.copy_location(ast.Constant("."), first.value)
            continue
        while node.body and _is_text(node.body[0]):  # the next text would take its place
            left_out = node.body.pop(0)
            if not node.body and not isinstance(node, ast.Module):
                node.body.append(ast.copy_location(ast.Pass(), left_out))
    return compile(tree, filename, "exec", dont_inherit=True, optimize=0)


def lighter(entries: Sequence[tuple[str, str, str]], code: dict[str, Any]) -> dict[str, Any]:
    """PyInstaller's compiled modules, those of silent packages compiled again."""
    result = dict(code)
    for name, path, _kind in entries:
        if name.partition(".")[0] in SPEAKING or not str(path).endswith(".py"):
            continue
        result[name] = without_docstrings(Path(path).read_bytes(), path)
    return result


def main() -> None:
    from PyInstaller import __main__ as pyinstaller
    from PyInstaller.building import api

    writer = api.ZlibArchiveWriter

    def write(filename: str, entries: Any, code_dict: dict[str, Any]) -> Any:
        return writer(filename, entries, code_dict=lighter(entries, code_dict))

    api.ZlibArchiveWriter = write
    pyinstaller.run(sys.argv[1:])


if __name__ == "__main__":
    main()
