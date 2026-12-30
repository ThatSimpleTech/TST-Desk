"""What a chat's closed-off space is started with (TD-5592)."""

from __future__ import annotations

import contextlib
import dataclasses
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from ..shell_sandbox import SandboxPlan
from . import box_runner

#: ``walls(command, bridge, pass_fds)``: the plan that runs *command* first in the box.
Walls = Callable[[str, Sequence[str], tuple[int, ...]], SandboxPlan]


def runner() -> tuple[list[str], str]:
    """How the runner is started, but for its descriptor, and what it reads.

    The packaged app is its own runner. A checkout's Python reads the program
    from its input, because the box may cover the folder it lies in. It gets
    a copy (``box_wire.sealed``), never the file.
    """
    if getattr(sys, "frozen", False):
        return [sys.executable, "--box-runner"], os.devnull
    return [sys.executable, "-I", "-S", "-"], box_runner.__file__


def as_first(plan: SandboxPlan) -> SandboxPlan:
    """*plan* with the runner as process 1 of the box.

    Linux lets nothing in there stop, end or interrupt that one. As any other
    process it could be stopped by a command, and the chat would wait for it.
    """
    return dataclasses.replace(plan, argv=[plan.argv[0], "--as-pid-1", *plan.argv[1:]])


def with_app(plan: SandboxPlan) -> SandboxPlan:
    """*plan* with the packaged app in sight, which an AppImage has under ``/tmp``."""
    if not getattr(sys, "frozen", False):
        return plan
    folder = str(Path(sys.executable).resolve().parent)
    at = plan.argv.index("--chdir")
    argv = [*plan.argv[:at], "--ro-bind", folder, folder, *plan.argv[at:]]
    return dataclasses.replace(plan, argv=argv)


def places_of(plan: SandboxPlan) -> dict[str, tuple[int, int]]:
    """The files and folders that the mounts of *plan* join, as they stand now."""
    options = plan.argv[: plan.argv.index("--")]
    places = {}
    for at, option in enumerate(options):
        if option in ("--bind", "--ro-bind", "--tmpfs"):
            # What is laid, too: the space's own folders lie elsewhere on the disk.
            for place in options[at + 1 : at + (2 if option == "--tmpfs" else 3)]:
                with contextlib.suppress(OSError):  # bubblewrap makes it, or it is out of sight
                    seen = os.stat(place)
                    places[place] = (seen.st_dev, seen.st_ino)
    return places
