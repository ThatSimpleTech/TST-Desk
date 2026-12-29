"""Which files a person opens to see what a job made (TD-5600).

When the first review round starts, the window can say that a first version is ready, and name
it. A job may have changed a hundred files by then. The result is what the goal or the list
names among them, three at most; or else what the reply on the screen names
(:mod:`tstd.reply_names`); or else the last page, document, picture, sound or film that changed.
Source code counts only when it is named: opened, it shows nobody how the work is.

Only files that the job itself changed count, so what the person gave as a source is no result.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Collection, Iterable, Sequence
from pathlib import Path

from .late import late_re as re
from .protocol import DaemonEvent, TaskListItem, TodoLoop, UserTurn, WorkGoal
from .reply_names import named_in_reply
from .restore_diff import is_name_only

#: So many files one result names.
MOST = 3

#: What a person reads: pages and documents.
_READ = frozenset(
    {
        *(".html", ".htm", ".pdf", ".docx", ".odt", ".rtf", ".epub", ".pptx", ".odp"),
        *(".xlsx", ".ods", ".csv", ".tsv", ".md", ".txt"),
    }
)
#: What a person looks at or listens to.
_SEEN = frozenset(
    {
        *(".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"),
        *(".mp4", ".webm", ".mov", ".mkv", ".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"),
    }
)
#: The page that a folder of pages opens on.
_FIRST_PAGES = frozenset({"index.html", "index.htm"})

_WORD = re.compile(r"[^\s\"'`<>()\[\]{},;:|*]+")


def result_files(
    changed: Iterable[str],
    folder: Path,
    goal: WorkGoal | None,
    steps: Sequence[TaskListItem],
    *,
    ignored: Callable[[Sequence[str]], Collection[str]],
    reply: str = "",
) -> list[str]:
    """The files that are the job's result, the one to open first at the front.

    *changed* are the files the job changed, as paths in *folder*, or whole ones for those
    outside it; *ignored* says which of them git is told to ignore; *reply* is what the job said
    to the person (:func:`said_in`). Reads the disk: only a file that is there and holds something
    is a result.
    """
    times = {path: at for path in {*changed} if (at := _changed_at(path, folder)) is not None}
    words = " ".join(part for step in steps for part in (step.content, step.check or ""))
    if goal is not None:
        words = f"{goal.request} {goal.quality} {goal.check} {words}"
    said = named_in(words, list(times)) or named_in_reply(reply, list(times), folder)
    if said:
        shown = [path for path in said if _rank(path) < 2]
        return sorted(shown or said, key=lambda path: _order(path, times))[:MOST]
    others = [path for path in times if _rank(path) < 2]
    others = sorted(set(others).difference(ignored(others)), key=lambda path: _order(path, times))
    return others[:1]


def said_in(events: Iterable[DaemonEvent]) -> str:
    """The reply that a person has on the screen of the turn in *events*, without what the agent
    told only the app, and with a corrected reply in the place of the wrong one."""
    from .turn_report import TurnReport  # its imports lead to the loop, which imports this

    report = TurnReport()
    for event in events:
        report.take(event)
    return report.text()


def by_person(event: DaemonEvent) -> bool:
    """Whether *event* is a message with which a person began a turn. The app begins one when a
    command in the background has ended (``from_app``, TD-5602): that goes on with the job."""
    return (
        isinstance(event, UserTurn)
        and event.steer is None
        and not getattr(event, "from_app", False)
    )


def place_in(file: Path, folder: Path) -> str:
    """*file* as a path in *folder*, or the whole path when it lies outside."""
    for top in (folder, folder.resolve()):
        if file.is_relative_to(top):
            return file.relative_to(top).as_posix()
    return file.as_posix()


def named_in(text: str, paths: Sequence[str]) -> list[str]:
    """Those of *paths* that *text* names, by their name or with the folders before it."""
    text = text.replace("\\", "/").casefold()
    words = {word.removeprefix("./").rstrip(".!?") for word in _WORD.findall(text)}
    found = []
    for path in paths:
        parts = path.casefold().split("/")
        tails = ("/".join(parts[at:]) for at in range(len(parts)))
        name = parts[-1]
        # "Makefile" and "notes" are words of any sentence; a name with a space is no one word.
        whole = " " in name and name in text
        if whole or any(tail in words for tail in tails if "." in name or "/" in tail):
            found.append(path)
    return found


def _changed_at(path: str, folder: Path) -> int | None:
    """When the file *path* last changed; None for what is no result: gone, empty, no file, one
    of the app's own, or one whose content is never shown."""
    if path.split("/")[0] == ".tst" or is_name_only(path):
        return None
    try:
        found = os.stat(folder / path)
    except (OSError, ValueError):
        return None
    return found.st_mtime_ns if found.st_size and (folder / path).is_file() else None


def _rank(path: str) -> int:
    suffix = os.path.splitext(path)[1].casefold()
    return 0 if suffix in _READ else 1 if suffix in _SEEN else 2


def _order(path: str, times: dict[str, int]) -> tuple[object, ...]:
    """The first page of the job's pages, then what is read, then what is seen; the last
    changed first."""
    parts = path.split("/")
    first = parts[-1].casefold() in _FIRST_PAGES
    return (not first, len(parts) if first else 0, _rank(path), -times[path], path)


def told_before(events: Iterable[DaemonEvent], goal: WorkGoal | None, *, goes_on: bool) -> bool:
    """Whether the chat's log already names a first version of this job.

    It does when this turn's log has one, also from before a restart. A turn that goes on with
    the job of an earlier one (*goes_on*) has the same goal, and nothing is told again.
    """
    request: str | None = None
    told: str | None = None
    here = earlier = False
    for event in events:
        if by_person(event):
            earlier, here = earlier or here, False
        elif isinstance(event, TodoLoop):
            request = event.goal.request if event.goal is not None else request
            if event.result:
                here, told = True, request
    same = told == (goal.request if goal is not None else None)
    return here or (goes_on and earlier and same)
