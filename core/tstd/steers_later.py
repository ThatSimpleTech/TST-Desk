"""Says in the chat that a file the agent wrote will steer later chats (TD-5579).

Skills, helpers' definitions, commands and memory stay writable for the agent
on purpose. In a trusted folder a new one loads in every later chat, so one bad
text, read once, could plant itself there, and nobody was told. Nothing is
held back and nothing is asked: the chat names the file, whichever tool wrote it.

The folders are looked at before a batch of calls and after it, which also finds
what a command or a script wrote. What the person saves in the app comes between
batches and is not told.
"""

from __future__ import annotations

from pathlib import Path

from .protocol import SteeringFileWritten, SteeringWritten

#: Where the loaders look (``folder_trust.project_files``).
_PLACES = (
    ("skill", ".tst/skills/*/SKILL.md"),
    ("skill", ".claude/skills/*/SKILL.md"),
    ("worker", ".tst/agents/*.md"),
    ("memory", ".tst/memory/*.md"),
    ("command", ".tst/commands/*.md"),
    ("command", ".claude/commands/*.md"),
)
#: The most files one event names.
_NAMED = 20

#: Each file by its path in the project, with its kind and its stamp.
Seen = dict[str, tuple[str, tuple[int, int, int]]]


def look(workspace: str) -> Seen:
    """The project's files that steer later chats, as they are now."""
    root = Path(workspace)
    seen: Seen = {}
    for kind, pattern in _PLACES:
        for path in root.glob(pattern):
            try:
                stat = path.stat()
            except OSError:
                continue
            stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            seen[path.relative_to(root).as_posix()] = (kind, stamp)
    return seen


def written(session_id: str, workspace: str, before: Seen) -> SteeringWritten | None:
    """What the chat is told of the files made or changed since *before*, or None."""
    files = [
        SteeringFileWritten.model_validate({"path": path, "kind": kind, "new": path not in before})
        for path, (kind, stamp) in sorted(look(workspace).items())
        if before.get(path) != (kind, stamp)
    ]
    if not files:
        return None
    return SteeringWritten(
        session_id=session_id,
        workspace_path=workspace,
        files=files[:_NAMED],
        more=max(0, len(files) - _NAMED),
        seq=1,
    )
