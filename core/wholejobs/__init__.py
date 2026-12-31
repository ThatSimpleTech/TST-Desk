"""Whole jobs from outside: an engine, a stand-in model, a played person.

An engine is a command. It is talked to through its socket, its files and its exit
only, so a job holds for an engine in any language. Nothing here imports the engine's
code (``test_runner.py`` makes sure of it). How to write a job: ``README.md``.
"""

from .answers import (
    Answer,
    call,
    call_text,
    cut,
    ending,
    pause,
    raw,
    refuse,
    reviewed,
    say,
    think,
    todo,
    together,
    wait,
)
from .checks import JobFailed, equal, holds, lacks, true
from .job import KEY, WOKEN, Job, job
from .request import Request
from .window import Message, Way, Window

__all__ = [
    "KEY",
    "WOKEN",
    "Answer",
    "Job",
    "JobFailed",
    "Message",
    "Request",
    "Way",
    "Window",
    "call",
    "call_text",
    "cut",
    "ending",
    "equal",
    "holds",
    "job",
    "lacks",
    "pause",
    "raw",
    "refuse",
    "reviewed",
    "say",
    "think",
    "todo",
    "together",
    "true",
    "wait",
]
