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
from .undo_steps import OTHERS, OWN, Step
from .undo_who import By


class Inseparable(Exception):
    """The agent's part and the others' can't be told apart in this file."""


def is_mixed(parts: Sequence[By]) -> bool:
    """Whether the agent and somebody else changed a file, and it is certain who did what."""
    words = set(parts)
    return bool(words & OWN) and bool(words & OTHERS) and words <= OWN | OTHERS


def took_away(steps: Sequence[Step]) -> bool:
    """Whether this chat removed the file, and somebody else had written in it.

    Such a file comes back as they had left it. When the person has typed in it
    since the chat's last message, a removal by a command isn't certain; but to
    bring a file back takes no word away. One that wasn't there at the message
    is only theirs when that is certain.
    """
    last, theirs = steps[-1], {s.by for s in steps[:-1]} - OWN
    if not last.gone or not (last.by in OWN or last.alone):
        return False
    return bool(theirs & OTHERS) if steps[0].made else bool(theirs) or last.by not in OWN


async def without_own(
    steps: Sequence[Step], env: dict[str, str], *, unsure_too: bool = False
) -> bytes | None:
    """The file as it is after *steps*, less this chat's part; None: it isn't there then.

    *unsure_too*: less what isn't certain as well. Raises :class:`Inseparable`.
    """
    text = _after(steps[-1])
    for step in reversed(steps):
        if step.by not in OWN and not (unsure_too and step.by == "unsure"):
            continue
        if text == _after(step):
            text = _before(step)
        elif text is not None and step.after is not None and step.before is not None:
            text = await _merged(text, step.after, step.before, env)
        else:
            raise Inseparable
    return text


def _before(step: Step) -> bytes | None:
    if step.before is None and not step.made:
        raise Inseparable  # its content is no small one
    return step.before


def _after(step: Step) -> bytes | None:
    if step.after is None and not step.gone:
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


__all__ = ["Inseparable", "is_mixed", "took_away", "without_own"]
