"""Which files a person opens to see what a job made (TD-5600).

When a review looks at the whole for the first time, the window can say that a first version is
ready, and name it. A job may have changed a hundred files by then. The result is, three files at
most, the first of these that there is:

1. what the goal or the list names,
2. what the reply on the screen names (:mod:`tstd.reply_names`), but for source code,
3. the page, document, picture, sound or film that changed last, and with none of them the last
   file of any other kind but source code, without what a tool makes by itself,
4. source code that the reply names: opened, it shows nobody how the work is.

The work may be of any kind: a part to print, a table, a bundle, a program. So the endings of
source code are listed, and a file with an ending that nobody here knows is a result.

Only files that the job itself changed count, so what the person gave as a source is no result.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import NamedTuple, TypeGuard

from .app_goal import sent_by_app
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
#: Source code: programs in their source, scripts, their settings and their lock files.
_SOURCE = frozenset(
    {
        *(".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".cs", ".fs", ".vb", ".java", ".kt"),
        *(".kts", ".scala", ".groovy", ".go", ".rs", ".zig", ".swift", ".m", ".mm", ".dart"),
        *(".py", ".pyi", ".pyx", ".rb", ".php", ".pl", ".pm", ".lua", ".r", ".jl", ".ex", ".exs"),
        *(".erl", ".hs", ".ml", ".mli", ".clj", ".cljs", ".elm", ".nim", ".pas", ".asm", ".s"),
        *(".js", ".cjs", ".mjs", ".jsx", ".ts", ".cts", ".mts", ".tsx", ".vue", ".svelte"),
        *(".astro", ".css", ".scss", ".sass", ".less", ".map", ".wat", ".glsl", ".wgsl", ".hlsl"),
        *(".ejs", ".erb", ".hbs", ".j2", ".jinja", ".liquid", ".mustache", ".pug", ".twig"),
        *(".sh", ".bash", ".zsh", ".fish", ".ps1", ".psm1", ".bat", ".cmd", ".awk", ".sed"),
        *(".sql", ".graphql", ".proto", ".prisma", ".scad", ".tf", ".tfvars", ".nix", ".hcl"),
        *(".json", ".jsonc", ".json5", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env"),
        *(".xml", ".properties", ".plist", ".editorconfig", ".service", ".patch", ".diff"),
        *(".gradle", ".cmake", ".mk", ".csproj", ".sln", ".gemspec", ".lock", ".lockb", ".mod"),
        *(".sum",),
    }
)
#: Source code by its name, whatever stands behind it: ``Dockerfile.dev``.
_SOURCE_NAMES = frozenset(
    {
        *("makefile", "gnumakefile", "dockerfile", "containerfile", "gemfile", "rakefile"),
        *("procfile", "jenkinsfile", "vagrantfile", "justfile", "brewfile", "gradlew"),
    }
)
_SOURCE_LISTS = re.compile(r"(?:requirements|constraints)[\w.-]*\.txt|cmakelists\.txt")
#: What a tool makes by itself: folders, endings and names.
_TOOL_FOLDERS = frozenset(
    {
        *("node_modules", "bower_components", "__pycache__", "site-packages", "venv"),
        *("htmlcov",),
    }
)
_TOOL_ENDINGS = frozenset(
    {
        *(".log", ".tmp", ".temp", ".cache", ".bak", ".swp", ".pid", ".pyc", ".pyo", ".o"),
        *(".class", ".tsbuildinfo", ".crdownload"),
    }
)
_TOOL_NAMES = frozenset({"nohup.out", "thumbs.db", "desktop.ini"})
#: What only tells about the work beside it.
_ABOUT = frozenset({"readme", "changelog", "license"})
#: What kind of file it is, the one that a person sooner opens first.
_READS, _SEES, _OTHER, _CODE = range(4)
#: The page that a folder of pages opens on.
_FIRST_PAGES = frozenset({"index.html", "index.htm"})


class _Found(NamedTuple):
    changed: int
    kind: int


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
    found = {path: at for path in {*changed} if (at := _look(path, folder)) is not None}
    in_order = partial(_order, found=found)
    words = " ".join(part for step in steps for part in (step.content, step.check or ""))
    if goal is not None:
        words = f"{goal.request} {goal.quality} {goal.check} {words}"
    wanted = named_in(words, list(found))
    told = [] if wanted else named_in_reply(reply, list(found), folder)
    shown = [path for path in wanted or told if found[path].kind < _CODE]
    if wanted or shown:
        first = sorted(shown or wanted, key=in_order)
        return sorted(first, key=lambda path: _stem(path) in _ABOUT)[:MOST]
    others = [path for path, at in found.items() if at.kind < _CODE and not _by_a_tool(path)]
    others = sorted(set(others).difference(ignored(others)), key=in_order)
    return others[:1] or sorted(told, key=in_order)[:MOST]


def said_in(events: Iterable[DaemonEvent]) -> str:
    """The reply that a person has on the screen of the turn in *events*, without what the agent
    told only the app, and with a corrected reply in the place of the wrong one. What was said
    before the app began the next turn of the same job stands above it."""
    from .turn_report import TurnReport  # its imports lead to the loop, which imports this

    report, before = TurnReport(), []
    for event in events:
        if isinstance(event, UserTurn) and event.steer is None and not by_person(event):
            before.append(report.text())
        report.take(event)
    return "\n\n".join(filter(None, [*before, report.text()]))


def by_person(event: DaemonEvent) -> TypeGuard[UserTurn]:
    """Whether *event* is a message of the person that began a turn. The app begins one when a
    command in the background has ended (``from_app``, TD-5602), and for the next step of an
    unattended run: both go on with the job."""
    return (
        isinstance(event, UserTurn)
        and event.steer is None
        and not event.from_app
        and not sent_by_app(event.content)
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


def _look(path: str, folder: Path) -> _Found | None:
    """When the file *path* last changed, and its kind; None for what is no result: gone, empty,
    no file, one of the app's own, or one whose content is never shown."""
    if path.split("/")[0] == ".tst" or is_name_only(path):
        return None
    try:
        there = os.stat(folder / path)
    except (OSError, ValueError):
        return None
    if not there.st_size or not stat.S_ISREG(there.st_mode):
        return None
    return _Found(there.st_mtime_ns, _kind(path))


def _by_a_tool(path: str) -> bool:
    """Whether a tool makes the file *path* by itself: a cache, a log, a package. A folder or a
    file with a dot before its name is hidden from people, too."""
    *folders, name = path.casefold().split("/")
    return (
        any(part.startswith(".") or part in _TOOL_FOLDERS for part in (*folders, name))
        or name in _TOOL_NAMES
        or name.endswith("~")
        or os.path.splitext(name)[1] in _TOOL_ENDINGS
    )


def _stem(path: str) -> str:
    return path.split("/")[-1].casefold().split(".")[0]


def _kind(path: str) -> int:
    name = path.split("/")[-1].casefold()
    suffix = os.path.splitext(name)[1]
    if _SOURCE_LISTS.fullmatch(name) or _stem(path) in _SOURCE_NAMES:
        return _CODE
    if suffix in _READ:
        return _READS
    if suffix in _SEEN:
        return _SEES
    return _CODE if suffix in _SOURCE or (name.startswith(".") and not suffix) else _OTHER


def _order(path: str, found: Mapping[str, _Found]) -> tuple[object, ...]:
    """The first page of the job's pages, then what is read, then what is seen, then the rest;
    the last changed first. What only tells about the work beside it comes last."""
    parts = path.split("/")
    first = parts[-1].casefold() in _FIRST_PAGES
    changed, kind = found[path]
    beside = _stem(path) in _ABOUT
    return (beside, not first, len(parts) if first else 0, kind, -changed, path)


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
