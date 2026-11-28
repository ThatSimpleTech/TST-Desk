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
# `<<: *a` and `<<: [*a, *b]`.
_MERGE = re.compile(
    r"^<<\s*:\s*(\*[A-Za-z0-9_.-]+|\[\s*\*[A-Za-z0-9_.-]+(?:\s*,\s*\*[A-Za-z0-9_.-]+)*\s*\])\s*(#.*)?$"
)
_MERGE_NAMES = re.compile(r"\*([A-Za-z0-9_.-]+)")


class _PlainDumper(yaml.SafeDumper):
    """Never writes anchors of its own: a split entry is a plain copy."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


# ── the check ─────────────────────────────────────────────────────────


def changed_paths(old: Any, new: Any, at: Path_ = ()) -> set[Path_]:
    """Every leaf path whose resolved value differs between *old* and *new*.

    A key added or removed is named by its leaves, so creating a missing
    ``credentials:`` header for one entry is a change to that entry only.
    A block emptied of its keys reads back as null: that is its keys removed.
    """
    if isinstance(old, dict) and (new is None or new == {}):
        new = {}
    if isinstance(new, dict) and (old is None or old == {}):
        old = {}
    if isinstance(old, dict) and isinstance(new, dict):
        out: set[Path_] = set()
        for key in set(old) | set(new):
            k = str(key)
            gone = object()
            o, n = old.get(key, gone), new.get(key, gone)
            if o is gone:
                o = {} if isinstance(n, dict) else None
                if not isinstance(n, dict) or not n:
                    out.add((*at, k))
                    continue
            if n is gone:
                n = {} if isinstance(o, dict) else None
                if not isinstance(o, dict) or not o:
                    out.add((*at, k))
                    continue
            out |= changed_paths(o, n, (*at, k))
        return out
    return set() if old == new else {at}


def stray_paths(old_text: str, new_text: str, intended: Iterable[Path_]) -> list[Path_]:
    """Changes outside every intended path, sorted. Empty when the edit is contained."""
    try:
        old = yaml.safe_load(old_text)
        new = yaml.safe_load(new_text)
    except yaml.YAMLError as e:
        raise ConfigError(
            f"The change was not saved: config.yaml would no longer load ({e})"
        ) from e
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


_BLOCK_SCALAR = re.compile(r":\s*[|>][-+0-9]*\s*(#.*)?$")


def _scalar_lines(lines: Sequence[str]) -> set[int]:
    """Lines inside a block scalar (`key: |`): text, never keys or aliases."""
    inside: set[int] = set()
    i = 0
    while i < len(lines):
        if _BLOCK_SCALAR.search(lines[i].split(" #", 1)[0] if " #" in lines[i] else lines[i]):
            base = _indent(lines[i])
            j = i + 1
            while j < len(lines) and (not lines[j].strip() or _indent(lines[j]) > base):
                inside.add(j)
                j += 1
            i = j
            continue
        i += 1
    return inside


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
    key, _, rest = lines[at].strip().partition(":")
    comment = rest.partition(" #")[2]
    note = f"  #{comment}" if comment else ""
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
        new = [f"{indent}{key}:{note}", *(f"{indent}  {line}" for line in body)]
    else:
        scalar = yaml.dump(value, Dumper=_PlainDumper, default_flow_style=True).strip()
        scalar = scalar.removesuffix("\n...").removesuffix("...").strip()
        new = [f"{indent}{key}: {scalar}{note}"]
    lines[at : _block_end(lines, at)] = new


def _uses(lines: Sequence[str], name: str) -> list[int]:
    """Lines that read anchor *name*: ``key: *name``, ``- *name`` or ``<<: *name``."""
    found = []
    text = _scalar_lines(lines)
    for i, line in enumerate(lines):
        if i in text:
            continue
        stripped = line.strip()
        merge = _MERGE.match(stripped)
        if merge is not None:
            if name in _MERGE_NAMES.findall(merge.group(1)):
                found.append(i)
            continue
        if stripped.startswith("- "):
            # A list item that is an alias: `- *name`.
            m = _ALIAS.match(stripped[2:].strip())
            if m is not None and m.group(1) == name:
                found.append(i)
            continue
        kv = _key_and_value(line)
        if kv is not None:
            m = _ALIAS.match(kv[1])
            if m is not None and m.group(1) == name:
                found.append(i)
    return found


def _child_indent(lines: Sequence[str], at: int) -> int | None:
    """Indent of the first key in the block opened on *at*, skipping blanks and comments."""
    for i in range(at + 1, _block_end(lines, at)):
        stripped = lines[i].strip()
        if stripped and not stripped.startswith("#"):
            return _indent(lines[i])
    return None


def _own_merge(lines: Sequence[str], at: int) -> int:
    """The line of a merge key directly in the block on *at*, or -1."""
    child = _child_indent(lines, at)
    if child is None:
        return -1
    for i in range(at + 1, _block_end(lines, at)):
        if _indent(lines[i]) == child and _MERGE.match(lines[i].strip()):
            return i
    return -1


def _inner_anchors(lines: Sequence[str], at: int) -> list[str]:
    """Anchors defined inside the block on *at* (on a key or a list item)."""
    names: list[str] = []
    text = _scalar_lines(lines)
    for i in range(at + 1, _block_end(lines, at)):
        if i in text:
            continue
        stripped = lines[i].strip().removeprefix("- ")
        value = (
            stripped.partition(":")[2].split(" #", 1)[0].strip() if ":" in stripped else stripped
        )
        for candidate in (value, stripped):
            m = _ANCHOR.match(candidate)
            if m is not None and m.group(1) not in names:
                names.append(m.group(1))
    return names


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
        alias = _ALIAS.match(value)
        if alias is not None:
            # Shared with the anchor's owner and everything else that reads it.
            name = alias.group(1)
            for i, line in enumerate(lines):
                kv2 = _key_and_value(line)
                owner = _ANCHOR.match(kv2[1]) if kv2 is not None else None
                if owner is not None and owner.group(1) == name:
                    out.append(_path_of(lines, i))
            for i in _uses(lines, name):
                reader = _path_of(lines, i)
                if _MERGE.match(lines[i].strip()):
                    reader = reader[:-1]
                if reader != path[:depth]:
                    out.append(reader)
            continue
        anchor = _ANCHOR.match(value)
        if anchor is not None:
            for i in _uses(lines, anchor.group(1)):
                reader = _path_of(lines, i)
                # A merge key's line names its owner: the block that merges.
                if _MERGE.match(lines[i].strip()):
                    reader = reader[:-1]
                if reader != path[:depth]:
                    out.append(reader)
        # A merge key directly in this block is a share too.
        if _own_merge(lines, at) >= 0:
            out.append(path[:depth])
    return out


def unshare(text: str, path: Path_, *, whole: bool = False) -> str:
    """*text* with the entries on *path* no longer shared with any other.

    *whole* says the node at *path* itself is replaced or removed (a reset, a
    delete), so readers of anchors defined inside it get their copies too.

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
            if _ALIAS.match(value) or _own_merge(lines, at) >= 0:
                # A plain copy keeps no anchor of its own: first give every
                # reader of an anchor defined in this block its own copy.
                if _split_inner_readers(lines, at, tree):
                    changed = True
                    break
                _expand(lines, at, _resolved(tree, here))
                changed = True
                break
            # At the edited node itself, an anchor defined anywhere in its
            # block may be read from outside it: a reset of the whole block
            # would leave those readers dangling.
            if whole and depth == len(path) and _split_inner_readers(lines, at, tree):
                changed = True
                break
            anchor = _ANCHOR.match(value)
            if anchor is not None:
                readers = _uses(lines, anchor.group(1))
                if readers:
                    # One reader per pass, from the bottom: a block about to
                    # become a plain copy first hands its own anchors' readers
                    # their copies, so nothing it defined is left dangling.
                    i = max(readers)
                    target = i
                    if _MERGE.match(lines[i].strip()):
                        target = max(j for j in range(i) if _indent(lines[j]) < _indent(lines[i]))
                    if not _split_inner_readers(lines, target, tree):
                        _expand(lines, target, _resolved(tree, _path_of(lines, target)))
                    changed = True
                    break
        if not changed:
            return text
        text = "\n".join(lines)
    raise ConfigError(
        "config.yaml shares this entry in a way TST Desk cannot split; edit it by hand"
    )


def _split_inner_readers(lines: list[str], at: int, tree: Any) -> bool:
    """Expand readers outside the block on *at* of anchors defined in it. True if any."""
    lo, hi = at, _block_end(lines, at)
    for name in _inner_anchors(lines, at):
        outside = [i for i in _uses(lines, name) if not lo <= i < hi]
        for i in sorted(outside, reverse=True):
            if _key_and_value(lines[i]) is None and not _MERGE.match(lines[i].strip()):
                raise ConfigError(
                    "config.yaml shares a list item through an anchor; give it its own copy "
                    "by hand, then try again"
                )
            target = i
            if _MERGE.match(lines[i].strip()):
                target = max(j for j in range(i) if _indent(lines[j]) < _indent(lines[i]))
            _expand(lines, target, _resolved(tree, _path_of(lines, target)))
        if outside:
            return True
    return False


# ── the write ─────────────────────────────────────────────────────────


def commit(
    config_path: Path, old_text: str, new_text: str, intended: Iterable[Path_], *, why: str = ""
) -> None:
    """The one write of a change: contained, loading, atomic, then remembered."""
    from .config_write import write_config

    check_contained(old_text, new_text, intended)
    # Keep Windows line endings where the file had them.
    try:
        crlf = b"\r\n" in config_path.read_bytes()
    except OSError:
        crlf = False
    write_config(config_path, new_text, why=why, newline="\r\n" if crlf else None)
