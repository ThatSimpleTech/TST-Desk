"""Config writes as one checked transaction, and shared entries split before an edit.

SETMODEL-01/02 and ONBOARD-01, as the audit of 0.5.8 found them: the writers
edit config.yaml by line to keep its comments, and the only guard was that the
result still loads. A role written through a model-level YAML anchor
(``main: &whole`` / ``copy: *whole``) was then changed on both models with no
word, because the file still loaded; every docs-style ``brain: &x`` entry was
refused outright; and a key removal unbound roles one write at a time, so a
failure halfway left the file half-changed.

Now a writer computes the whole new text, then ``commit`` checks it before the
one atomic write: it loads, and the resolved trees differ only under the paths
the writer meant to change. Before editing, ``unshare`` gives the edited entry
its own copy wherever it shares one through an anchor, so an edit lands on the
one role and the others keep what they had.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import yaml

from .config import ConfigError

Path_ = tuple[str, ...]

_ALIAS = re.compile(r"^\*([A-Za-z0-9_.-]+)\s*$")
_ANCHOR = re.compile(r"^&([A-Za-z0-9_.-]+)\b")
_MERGE = re.compile(r"^<<\s*:\s*\*([A-Za-z0-9_.-]+)\s*$")


class _PlainDumper(yaml.SafeDumper):
    """Never writes anchors of its own: a split entry is a plain copy."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


# ── the check ─────────────────────────────────────────────────────────


def changed_paths(old: Any, new: Any, at: Path_ = ()) -> set[Path_]:
    """Every leaf path whose resolved value differs between *old* and *new*."""
    # A block emptied of its keys reads back as null: that is its keys removed.
    if isinstance(old, dict) and old and new is None:
        new = {}
    if isinstance(new, dict) and new and old is None:
        old = {}
    if isinstance(old, dict) and isinstance(new, dict):
        out: set[Path_] = set()
        for key in set(old) | set(new):
            k = str(key)
            if key not in old or key not in new:
                out.add((*at, k))
            else:
                out |= changed_paths(old[key], new[key], (*at, k))
        return out
    return set() if old == new else {at}


def stray_paths(old_text: str, new_text: str, intended: Iterable[Path_]) -> list[Path_]:
    """Changes outside every intended path, sorted. Empty when the edit is contained."""
    old = yaml.safe_load(old_text)
    new = yaml.safe_load(new_text)
    wanted = list(intended)
    return sorted(p for p in changed_paths(old, new) if not any(p[: len(w)] == w for w in wanted))


def check_contained(old_text: str, new_text: str, intended: Iterable[Path_]) -> None:
    """Refuse a change that reaches past what the writer meant to change."""
    stray = stray_paths(old_text, new_text, intended)
    if stray:
        named = ", ".join(".".join(p) for p in stray[:4])
        more = f" and {len(stray) - 4} more" if len(stray) > 4 else ""
        raise ConfigError(
            f"The change was not saved: it would also have changed {named}{more} "
            "in config.yaml (an entry shared through a YAML anchor). Nothing was written."
        )


# ── splitting a shared entry ──────────────────────────────────────────


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _key_and_value(line: str) -> tuple[str, str] | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or stripped.startswith("- "):
        return None
    key, sep, rest = stripped.partition(":")
    if not sep:
        return None
    return key.strip().strip("\"'"), rest.split(" #", 1)[0].strip()


def _path_of(lines: Sequence[str], index: int) -> Path_:
    """The key path of the mapping key on *index*, from its parents' indents."""
    parts: list[str] = []
    want = _indent(lines[index]) + 1
    for i in range(index, -1, -1):
        kv = _key_and_value(lines[i])
        if kv is None or _indent(lines[i]) >= want:
            continue
        parts.append(kv[0])
        want = _indent(lines[i])
        if want == 0:
            break
    return tuple(reversed(parts))


def _line_of(lines: Sequence[str], path: Path_) -> int:
    """Index of the line that holds the key at *path*, or -1."""
    for i, line in enumerate(lines):
        kv = _key_and_value(line)
        if kv is not None and kv[0] == path[-1] and _path_of(lines, i) == path:
            return i
    return -1


def _resolved(tree: Any, path: Path_) -> Any:
    node = tree
    for part in path:
        if not isinstance(node, dict):
            return None
        node = next((v for k, v in node.items() if str(k) == part), None)
    return node


def _block_end(lines: Sequence[str], at: int) -> int:
    base = _indent(lines[at])
    for i in range(at + 1, len(lines)):
        if lines[i].strip() and not lines[i].strip().startswith("#") and _indent(lines[i]) <= base:
            return i
    return len(lines)


def _expand(lines: list[str], at: int, value: Any) -> None:
    """Replace the entry on *at* (and its block) with a plain copy of *value*."""
    indent = " " * _indent(lines[at])
    key = lines[at].strip().partition(":")[0]
    if isinstance(value, (dict, list)) and value:
        body = (
            yaml.dump(
                value,
                Dumper=_PlainDumper,
                default_flow_style=False,
                sort_keys=False,
                allow_unicode=True,
            )
            .rstrip("\n")
            .split("\n")
        )
        new = [f"{indent}{key}:", *(f"{indent}  {line}" for line in body)]
    else:
        scalar = yaml.dump(value, Dumper=_PlainDumper, default_flow_style=True).strip()
        scalar = scalar.removesuffix("\n...").removesuffix("...").strip()
        new = [f"{indent}{key}: {scalar}"]
    lines[at : _block_end(lines, at)] = new


def _uses(lines: Sequence[str], name: str) -> list[int]:
    """Lines that read anchor *name*: ``key: *name`` or ``<<: *name``."""
    found = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        if _MERGE.match(stripped):
            if _MERGE.match(stripped).group(1) == name:  # type: ignore[union-attr]
                found.append(i)
            continue
        kv = _key_and_value(line)
        if kv is not None:
            m = _ALIAS.match(kv[1])
            if m is not None and m.group(1) == name:
                found.append(i)
    return found


def shared_on_path(text: str, path: Path_) -> list[Path_]:
    """The entries an edit at *path* would share through an anchor (for the window's mark)."""
    lines = text.split("\n")
    out: list[Path_] = []
    for depth in range(1, len(path) + 1):
        at = _line_of(lines, path[:depth])
        if at < 0:
            break
        kv = _key_and_value(lines[at])
        assert kv is not None
        value = kv[1]
        if _ALIAS.match(value):
            out.append(path[:depth])
            continue
        anchor = _ANCHOR.match(value)
        if anchor is not None:
            out.extend(_path_of(lines, i) for i in _uses(lines, anchor.group(1)))
        # A merge key inside the block is a share too.
        for i in range(at + 1, _block_end(lines, at)):
            if _MERGE.match(lines[i].strip()) and _indent(lines[i]) > _indent(lines[at]):
                out.append(path[:depth])
                break
    return out


def unshare(text: str, path: Path_) -> str:
    """*text* with the entries on *path* no longer shared with any other.

    Walking down *path*: an entry that is an alias (``copy: *whole``) or holds
    a merge key becomes a plain copy of what it resolved to; an entry that is
    an anchor others read (``brain: &x``) keeps its anchor and every reader
    becomes a plain copy instead. Every resolved value stays as it was, so the
    file means the same thing; only the next edit stops spreading.
    """
    for _ in range(64):  # each pass removes at least one share
        lines = text.split("\n")
        tree = yaml.safe_load(text)
        changed = False
        for depth in range(1, len(path) + 1):
            here = path[:depth]
            at = _line_of(lines, here)
            if at < 0:
                break
            kv = _key_and_value(lines[at])
            assert kv is not None
            value = kv[1]
            merge = next(
                (
                    i
                    for i in range(at + 1, _block_end(lines, at))
                    if _MERGE.match(lines[i].strip())
                    and _indent(lines[i]) == _indent(lines[at + 1] if at + 1 < len(lines) else "")
                ),
                -1,
            )
            if _ALIAS.match(value) or merge >= 0:
                _expand(lines, at, _resolved(tree, here))
                changed = True
                break
            anchor = _ANCHOR.match(value)
            if anchor is not None:
                readers = _uses(lines, anchor.group(1))
                if readers:
                    # From the bottom, so an expansion does not move the rest.
                    for i in sorted(readers, reverse=True):
                        reader = _path_of(lines, i)
                        if _MERGE.match(lines[i].strip()):
                            owner = max(
                                j for j in range(i) if _indent(lines[j]) < _indent(lines[i])
                            )
                            _expand(lines, owner, _resolved(tree, _path_of(lines, owner)))
                        else:
                            _expand(lines, i, _resolved(tree, reader))
                    changed = True
                    break
        if not changed:
            return text
        text = "\n".join(lines)
    raise ConfigError(
        "config.yaml shares this entry in a way TST Desk cannot split; edit it by hand"
    )


# ── the write ─────────────────────────────────────────────────────────


def commit(
    config_path: Path, old_text: str, new_text: str, intended: Iterable[Path_], *, why: str = ""
) -> None:
    """The one write of a change: contained, loading, atomic, then remembered."""
    from .config_write import write_config

    check_contained(old_text, new_text, intended)
    write_config(config_path, new_text, why=why)
