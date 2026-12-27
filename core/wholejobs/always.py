"""What holds for every job, whatever it is about."""

from __future__ import annotations

from . import box
from .job import KEY, Job
from .window import Window


def look(job: Job) -> str:
    """What is wrong with the finished job, in one sentence, or nothing."""
    for window in job.windows:
        if gap := _gap(window):
            return gap
    return _key_told(job)


def _gap(window: Window) -> str:
    """The messages of a chat are numbered one by one; a window drops what is out of turn."""
    last: dict[str, int] = {}
    for message in window.messages:
        chat = message.get("session_id")
        if message.get("type") == "log_trimmed" and chat:
            last[chat] = int(message["earliest_seq"]) - 1
        if not chat or "ts" not in message or "seq" not in message:
            continue
        before, now = last.get(chat), int(message["seq"])
        if before is not None and now > before + 1:
            return (
                f"window {window.number} got message {now} ({message['type']}) of its chat "
                f"after {before}: it drops it and everything after"
            )
        last[chat] = now
    return ""


def _key_told(job: Job) -> str:
    """The key a person typed is in the key store and in the calls to its server, only there."""
    secret = KEY.encode()
    for window in job.windows:
        for message in window.messages:
            if KEY in str(message):
                return f"window {window.number} was sent the key in a {message.get('type')}"
    for request in [r for model in job.models for r in model.requests]:
        if secret in request.raw:
            return f"the key is in the text of request {request.number} to the model"
    engine = job.recording.folder / "engine"
    for folder in (box.DATA, engine):
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            # With --watch the list of opened files has what was sent, too.
            if not path.name.startswith("files-") and secret in path.read_bytes():
                return f"the key stands in the file {path.relative_to(folder)}"
    return ""
