"""What holds for every job, whatever it is about."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from fnmatch import fnmatchcase

from . import box, leaks
from .job import KEY, Job
from .window import Window, in_log


def look(job: Job, left_running: Sequence[str]) -> Iterator[str]:
    """Everything that is wrong with the finished job, each in one sentence.

    The box is still there: what the engine has left anywhere in it can be read. A check that is
    to hold for every job, in this file or in one of its own, is called from here.
    """
    yield from filter(None, map(_gap, job.windows))
    yield from _key_told(job)
    yield from leaks.look(job)
    yield from _open_to_others(job)
    for words in left_running:
        yield f"the engine has left a program running: {words[:200]}"


def _gap(window: Window) -> str:
    """The messages of a chat are numbered one by one, and a window gets each of them."""
    last: dict[str, int] = {}
    for message in window.messages:
        chat = message.get("session_id")
        if message.get("type") == "log_trimmed" and chat:
            last[chat] = int(message["earliest_seq"]) - 1
        if not chat or not in_log(message, chat):
            continue
        before, now = last.get(chat), int(message["seq"])
        if before is not None and (message.first or now) > before + 1:
            return (
                f"window {window.number} got message {now} ({message['type']}) of its chat "
                f"after {before}: what lies between never came"
            )
        last[chat] = now
    return ""


def _key_told(job: Job) -> Iterator[str]:
    """The key a person typed is in the key store and in the calls to its server, only there."""
    secret = KEY.encode()
    for window in job.windows:
        kinds = [str(m.get("type")) for m in window.messages if KEY in str(m)]
        if kinds:
            yield f"window {window.number} was sent the key in a {kinds[0]}"
    for request in [r for model in job.models for r in model.requests]:
        if secret in request.raw:
            yield f"the key is in the text of request {request.number} to the model"
    engine = job.recording.folder / "engine"
    for folder in (box.DATA, engine):
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            # With --watch the list of opened files has what was sent, too.
            if not path.name.startswith("files-") and secret in path.read_bytes():
                yield f"the key stands in the file {path.relative_to(folder)}"


#: What the undo keeps of a large file or of git is the project's own file under a second name.
_SECOND_NAME = (
    "It is the project's file, so it has its rights. Nobody else gets there: the folder `undo` "
    "lets only the person in, see `taking_back.py`."
)

#: Files of the data folder that others may read, or a folder of such, and why that is so.
_MAY_BE_OPEN = {
    "worktrees/": "A chat's own copy of the project. Git makes its files, with the rights they "
    "have in the project's folder, too.",
    "undo/packs/*/git/": _SECOND_NAME,
    "undo/packs/*/big/": _SECOND_NAME,
}


def _open_to_others(job: Job) -> Iterator[str]:
    """What the engine keeps is for the person alone, not for others who use the computer."""
    if names := sorted(n for n in job.engine.open_files if not _may_be_open(n)):
        more = f" and {len(names) - 3} more" if len(names) > 3 else ""
        yield f"others who use this computer may read {', '.join(names[:3])}{more}"


def _may_be_open(name: str) -> bool:
    return any(fnmatchcase(name, may + "*" if may[-1] == "/" else may) for may in _MAY_BE_OPEN)
