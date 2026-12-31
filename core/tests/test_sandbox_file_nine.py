"""A sandboxed command whose network channel is file number 9 (TD-5592).

The seccomp filter came in on number 9 whatever the plan passed in. When the
channel happened to have that number, the filter took its place, and the
command died with "Bad file descriptor" before it started.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.test_shell_sandbox import needs_bwrap
from tstd.sandbox import egress
from tstd.shell_sandbox import SandboxSection, build_plan

ON = SandboxSection(enabled=True, network="allowlist")


def _plan(ws: Path, fds: tuple[int, ...]) -> tuple[str, int]:
    """The line for the host shell, and the number it names to bubblewrap."""
    plan = build_plan(str(ws), "true", ON, home=ws / "nohome", pass_fds=fds)
    text = plan.shell_text()
    words = text.split()
    return text, int(words[words.index("--seccomp") + 1])


def test_the_filter_keeps_away_from_what_is_passed_in(tmp_path: Path) -> None:
    for fds, number in (((), 9), ((7,), 9), ((9,), 8), ((9, 8), 7), ((8, 30), 9)):
        text, told = _plan(tmp_path, fds)
        assert told == number, fds
        assert text.split()[-2] == f"{number}<", fds


@pytest.fixture
def nine() -> Iterator[None]:
    """The test may use file number 9; who had it gets it back."""
    saved = None
    with contextlib.suppress(OSError):
        saved = os.dup(9)
        inheritable = os.get_inheritable(9)
    yield
    if saved is None:
        os.close(9)
    else:
        os.dup2(saved, 9, inheritable)
        os.close(saved)


@needs_bwrap
async def test_a_command_starts_when_its_channel_is_number_nine(tmp_path: Path, nine: None) -> None:
    channel = egress.open_channel("s", "t", ["allowed.test"])
    assert channel is not None
    os.dup2(channel.child_fd, 9)
    bridge = ["9" if part == str(channel.child_fd) else part for part in channel.bridge]
    plan = build_plan(str(tmp_path), "echo it ran", ON, bridge=bridge, pass_fds=(9,))
    try:
        proc = await asyncio.create_subprocess_shell(
            plan.shell_text(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            pass_fds=plan.pass_fds,
        )
        said, _ = await proc.communicate()
    finally:
        channel.close()
    assert (proc.returncode, said) == (0, b"it ran\n")
