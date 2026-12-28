"""How a job says that something is not as a person should get it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class JobFailed(AssertionError):
    """The job did not go as it should; the text says what a person would have met."""


class _Known:
    """The faults the job is marked with, and those of them that it has met."""

    def __init__(self) -> None:
        self.fault: Callable[[str], str] = lambda _why: ""
        #: What the checks said when they met one.
        self.met: list[str] = []


#: One job runs in a process, so there is one.
known = _Known()


def failed(why: str) -> bool:
    """A check that did not hold: the job ends here, but for a fault it is marked with.

    That one is noted, and the job goes on to its other checks: another fault must not hide
    behind it. The answer is always False, for a check that says nothing once this one failed.
    """
    if not known.fault(why):
        raise JobFailed(why)
    known.met.append(why)
    return False


def equal(got: Any, want: Any, what: str) -> bool:
    """*got* is exactly *want*."""
    return got == want or failed(f"{what}: {got!r} instead of {want!r}")


def holds(text: str, part: str, what: str) -> bool:
    """*part* stands in *text*."""
    return part in text or failed(f"{what}: {part!r} is not in {text[-600:]!r}")


def lacks(text: str, part: str, what: str) -> bool:
    """*part* stands nowhere in *text*."""
    if part not in text:
        return True
    at = text.index(part)
    return failed(f"{what}: {part!r} is in it: {text[max(0, at - 80) : at + 120]!r}")


def true(right: object, what: str) -> bool:
    """*right* is true."""
    return bool(right) or failed(what)
