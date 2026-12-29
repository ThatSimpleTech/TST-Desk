"""Taking the agent's changes out of a file and leaving everybody else's in (TD-5585).

A file that the agent changed and the person typed in has both kinds of steps
in the undo store. They are walked back from the last one: where the text is as
the agent left it, its change is simply taken back; where somebody typed
meanwhile, ``git merge-file`` takes only the agent's lines out. When both
changed the same lines there is no telling them apart, and the person decides.
"""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import Sequence
from pathlib import Path

from .git_raw import run_git
from .undo_view import Step
from .undo_who import By

#: Whose changes a person takes back without being asked: this chat's own.
OWN: frozenset[By] = frozenset({"this", "running"})
#: And whose stay in a file that both changed.
OTHERS: frozenset[By] = frozenset({"hand", "other_chat"})


class Inseparable(Exception):
    """The agent's part and the others' can't be told apart in this file."""


def is_mixed(parts: Sequence[By]) -> bool:
    """Whether the agent and somebody else changed a file, and it is certain who did what."""
    words = set(parts)
    return bool(words & OWN) and bool(words & OTHERS) and words <= OWN | OTHERS


async def without_own(steps: Sequence[Step], env: dict[str, str]) -> bytes | None:
    """The file as it is after *steps*, less this chat's part; None: it isn't there then.

    Raises :class:`Inseparable`.
    """
    text = _after(steps[-1])
    for step in reversed(steps):
        if step.by not in OWN:
            continue
        if text == _after(step):
            text = _before(step)
        elif step.whole and text is not None:
            text = await _merged(text, step.after, step.before, env)
        else:
            raise Inseparable
    return text


def _before(step: Step) -> bytes | None:
    if step.made:
        return None
    if not step.whole and not step.gone:
        raise Inseparable  # its content is no small one
    return step.before


def _after(step: Step) -> bytes | None:
    if step.gone:
        return None
    if not step.whole and not step.made:
        raise Inseparable
    return step.after


async def _merged(text: bytes, after: bytes, before: bytes, env: dict[str, str]) -> bytes:
    """*text*, in which the change from *before* to *after* is taken back."""
    with tempfile.TemporaryDirectory(prefix="tstd-undo-") as made:
        folder = Path(made)

        def lay_out() -> None:
            for name, content in (("text", text), ("after", after), ("before", before)):
                (folder / name).write_bytes(content)

        await asyncio.to_thread(lay_out)
        try:
            code, out, _ = await run_git(
                folder, "merge-file", "-p", "-q", "text", "after", "before", env=env
            )
        except OSError as e:  # no git on this computer
            raise Inseparable from e
    if code != 0:
        raise Inseparable
    return out


__all__ = ["OTHERS", "OWN", "Inseparable", "is_mixed", "without_own"]
