"""Built-in tool handlers — filesystem write tools (TD-604).

Writes are atomic — a temp file in the target's directory plus
``os.replace`` — so a failed write never leaves a partial file behind.
The file keeps its permission bits and its line endings (TD-5496).
Handlers consume paths the boundary guard (TD-602) has already
canonicalized and checked, and fail loudly by raising: dispatch turns
the exception into a structured ``handler_error`` result, which also
keeps a failed write from being checkpointed (TD-705).

Handlers are thin async wrappers: the blocking filesystem work runs in a
worker thread via ``asyncio.to_thread`` so the event loop never stalls
(AGENTS.md §6).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..held_folder import held
from .covered import note_written
from .edit_hint import TextIndex, lines_text
from .line_endings import EndedText, plain


def _write_in(root: Path | None, target: Path, content: str) -> None:
    """Write *content* to *target*, in the project at *root* where it was allowed.

    A command may have put a link in the way since then (TD-5592).
    """
    if root is None:
        _atomic_write(target, content)
        return
    abs_target = Path(os.path.abspath(target))
    real_root = root.resolve()
    if not (
        abs_target.is_relative_to(os.path.abspath(root)) or abs_target.is_relative_to(real_root)
    ):
        _atomic_write(target, content)
        return
    with held(target.parent, real_root, make=True) as folder:
        _atomic_write(folder / target.name, content)


def _atomic_write(target: Path, content: str) -> None:
    """Write *content* to *target* atomically: temp file plus rename.

    The temp file is created in the target's own directory so the rename
    is guaranteed to be atomic (same filesystem).  Parent directories are
    created as needed.  On any failure the temp file is removed and the
    previous target is left untouched.  Line endings are written as they
    are in *content*, and a file that was there keeps its permission bits
    (TD-5496).
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        before = target.stat()
    except FileNotFoundError:
        before = None
    # A new file takes 0666 less the umask, which the kernel applies here.
    # A replaced file's text stays private until its own bits are copied.
    created_as = 0o666 if before is None else 0o600
    tmp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(
            tmp,
            "x",
            encoding="utf-8",
            newline="",
            opener=lambda name, flags: os.open(name, flags, created_as),
        ) as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        if before is not None:
            _keep_access(tmp, before)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)  # Windows removes no file that is read-only
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _keep_access(tmp: Path, before: os.stat_result) -> None:
    """Give *tmp* the group and the permission bits the file had.

    The group first: read access for a web server's group means nothing if
    the group is now the user's own. It can only be kept when the user is in
    it, so a refusal is no reason to fail the write.
    """
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            os.chown(tmp, -1, before.st_gid)
    os.chmod(tmp, before.st_mode & 0o777)


def _workspace_root(session: object | None) -> Path | None:
    raw = getattr(session, "workspace_path", None) if session is not None else None
    return Path(raw) if isinstance(raw, str) and raw else None


def _enforce_memory_cap(path: Path, proposed: str, session: object | None) -> None:
    """Refuse a memory-file write that the line cap forbids (TD-2103)."""
    from ..memory_store import check_memory_write, memory_max_lines, path_is_memory_file

    if not path_is_memory_file(path, _workspace_root(session)):
        return
    check_memory_write(path, proposed, memory_max_lines(session))


# The agent's writes never record folder trust (audit of 0.5.10): a memory,
# command or instruction file it creates or changes waits for the trust card,
# so a prompt injection cannot make itself load in the next session.


def _raw_text(path: Path) -> str:
    """The file's text with its line endings exactly as they are on disk."""
    return path.read_bytes().decode("utf-8")


def _fs_write(path: Path, content: str, append: bool, session: object | None) -> str:
    existed = path.exists()
    before = ""
    if append and existed:
        before = _raw_text(path)
    elif existed:
        # Read only for its line endings; a file that isn't text has none.
        with contextlib.suppress(OSError, UnicodeDecodeError):
            before = _raw_text(path)
    file = EndedText.of(before)
    if "\r" in content:
        written = content  # endings the call wrote out are what it asked for
    elif append:
        written = content.replace("\n", file.main)
    else:
        written = file.rewritten(content).raw()
    proposed = before + written if append else written
    _enforce_memory_cap(path, proposed, session)
    _write_in(_workspace_root(session), path, proposed)
    note_written(path, proposed.encode("utf-8"))
    verb = "appended to" if append else ("overwrote" if existed else "created")
    # The bytes on disk are not the ones the call sent, so say why.
    kept = f"; kept its {file.kind} line endings" if existed and written != content else ""
    return f"wrote {len(written.encode('utf-8'))} bytes; {verb} {path}{kept}"


#: Most replacements one ``fs_edit`` call may carry (TD-5270).
MAX_EDITS = 20
#: What each of them holds.
EDIT_ITEM_KEYS = ("old_string", "new_string", "replace_all")


@dataclass(frozen=True)
class Edit:
    """One replacement: an exact string, its replacement, and whether every
    occurrence goes or exactly one must exist."""

    old_string: str
    new_string: str
    replace_all: bool = False


def edits_from_arguments(
    old_string: str | None,
    new_string: str | None,
    replace_all: bool,
    edits: list[dict[str, Any]] | None,
) -> list[Edit]:
    """The call's replacements, from whichever of its two forms it used.

    One pair at the top level, or a list under ``edits``: exactly one of the
    two. Anything else is the caller's mistake and changes nothing.
    """
    single = old_string is not None or new_string is not None
    if edits is not None and single:
        raise ValueError("give old_string and new_string, or edits, not both")
    if edits is None:
        if old_string is None or new_string is None:
            raise ValueError("give old_string and new_string, or a list of edits")
        return [Edit(old_string, new_string, replace_all)]
    if not edits:
        raise ValueError("edits is empty — nothing to change")
    if len(edits) > MAX_EDITS:
        raise ValueError(f"too many edits: {len(edits)} (at most {MAX_EDITS} in one call)")
    out: list[Edit] = []
    for index, item in enumerate(edits, start=1):
        old, new = item.get("old_string"), item.get("new_string")
        if not isinstance(old, str) or not old or not isinstance(new, str):
            raise ValueError(f"edit {index} needs old_string (not empty) and new_string")
        if unknown := sorted(set(item) - set(EDIT_ITEM_KEYS)):
            raise ValueError(
                f"edit {index} has no {', '.join(map(repr, unknown))}: "
                f"an edit takes {', '.join(EDIT_ITEM_KEYS)}"
            )
        out.append(Edit(old, new, bool(item.get("replace_all", False))))
    return out


@dataclass(frozen=True)
class Missed:
    """An edit that was left out: what was wrong, and where to look."""

    why: str


def apply_edits(content: str, edits: list[Edit], where: str) -> tuple[str, list[int | Missed]]:
    """*content* after *edits*, in order, and what became of each.

    Each edit sees the text the one before it left. One that cannot apply is
    left out and the rest still go in (TD-5497): its place in the list
    holds a :class:`Missed` instead of the number of places changed. When
    none can apply it is an error, so the caller writes nothing. Edits match
    whatever line endings *content* uses, and lines they don't touch keep
    theirs (TD-5496).
    """
    before = text = EndedText.of(content)
    done: list[int | Missed] = []
    misses: dict[int, int] = {}
    for at, edit in enumerate(edits):
        changed, found = text.replace(edit.old_string, edit.new_string)
        if found == 1 or (found and edit.replace_all):
            text = changed
        else:
            misses[at] = found
        done.append(found)
    if misses:
        # Looked up in the text as it ends up, so the lines are the ones the
        # model finds in the file afterwards.
        index = TextIndex(text.text)
        for at, found in misses.items():
            done[at] = Missed(_why(index, edits[at], found, before))
    if len(misses) == len(edits):
        raise ValueError(_none_applied(done, where))
    return text.raw(), done


def _why(index: TextIndex, edit: Edit, found: int, before: EndedText) -> str:
    target = plain(edit.old_string)
    if found:
        there = index.lines_with(target)
        # A later edit may have changed some of them; then the list is off.
        lines = f" ({lines_text(there)})" if len(there) == found else ""
        return (
            f"target string is ambiguous: {found} occurrences{lines} — include more "
            "surrounding context so exactly one matches, or set replace_all"
        )
    earlier = " An earlier edit in this call changed it." if target in before.text else ""
    return f"target string not found.{earlier} {index.explain(target)}"


def _missed_lines(done: list[int | Missed]) -> str:
    return "\n\n".join(
        f"edit {n}: {each.why}" for n, each in enumerate(done, start=1) if isinstance(each, Missed)
    )


def _none_applied(done: list[int | Missed], where: str) -> str:
    if len(done) == 1 and isinstance(done[0], Missed):
        return f"nothing was changed in '{where}': {done[0].why}"
    return (
        f"none of the {len(done)} edits matched '{where}' — nothing was changed"
        f"\n\n{_missed_lines(done)}"
    )


def _fs_edit(path: Path, edits: list[Edit], session: object | None) -> str:
    if not path.exists():
        raise FileNotFoundError(f"'{path}' does not exist — use fs_write to create it")
    if path.is_dir():
        raise ValueError(f"'{path}' is a directory, not a file")
    proposed, done = apply_edits(_raw_text(path), edits, str(path))
    _enforce_memory_cap(path, proposed, session)
    # One write for the whole call: a batch is one change to the file.
    _write_in(_workspace_root(session), path, proposed)
    note_written(path, proposed.encode("utf-8"))
    counts = [each for each in done if isinstance(each, int)]
    if len(done) == 1:
        return f"edited {path}: replaced {_occurrences(counts[0])}"
    each = f"replaced {', '.join(str(n) for n in counts)} ({_occurrences(sum(counts))})"
    if len(counts) == len(done):
        return f"edited {path}: {len(done)} edits, {each}"
    return _partly_applied(path, done, len(counts), each)


def _partly_applied(path: Path, done: list[int | Missed], applied: int, each: str) -> str:
    """The answer for a batch of which only some went in.

    The call still counts as a success: the file did change, and the diff,
    the checkpoint and the change tracking all go by that. So the first line
    has to say what is missing.
    """
    missed = [n for n, one in enumerate(done, start=1) if isinstance(one, Missed)]
    which = f"edit{'' if len(missed) == 1 else 's'} {', '.join(str(n) for n in missed)}"
    return (
        f"WARNING: {len(missed)} of {len(done)} edits {'was' if len(missed) == 1 else 'were'} "
        f"NOT applied ({which}). The other {applied} {'was' if applied == 1 else 'were'} "
        f"written to {path}: {each}.\n\n"
        f"{_missed_lines(done)}\n\n"
        "Send only what was not applied again, corrected. Line numbers are those of the "
        "file with the other edits in it."
    )


def _occurrences(count: int) -> str:
    return "1 occurrence" if count == 1 else f"{count} occurrences"


async def fs_write(
    session: object, path: str, content: str, append: bool = False, tool_call_id: str = ""
) -> str:
    """Create or overwrite a file; parent directories created (TD-604)."""
    return await asyncio.to_thread(_fs_write, Path(path), content, append, session)


async def fs_edit(
    session: object,
    path: str,
    old_string: str | None = None,
    new_string: str | None = None,
    replace_all: bool = False,
    edits: list[dict[str, Any]] | None = None,
    tool_call_id: str = "",
) -> str:
    """Exact string replacement in one file (TD-604): one, every occurrence
    of one, or several in order (TD-5270), where the ones that match are
    written and the answer names the others (TD-5497)."""
    wanted = edits_from_arguments(old_string, new_string, replace_all, edits)
    return await asyncio.to_thread(_fs_edit, Path(path), wanted, session)
