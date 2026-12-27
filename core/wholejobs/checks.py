"""How a job says that something is not as a person should get it."""

from __future__ import annotations

from typing import Any


class JobFailed(AssertionError):
    """The job did not go as it should; the text says what a person would have met."""


def equal(got: Any, want: Any, what: str) -> None:
    """*got* is exactly *want*."""
    if got != want:
        raise JobFailed(f"{what}: {got!r} instead of {want!r}")


def holds(text: str, part: str, what: str) -> None:
    """*part* stands in *text*."""
    if part not in text:
        raise JobFailed(f"{what}: {part!r} is not in {text[-600:]!r}")


def lacks(text: str, part: str, what: str) -> None:
    """*part* stands nowhere in *text*."""
    if part in text:
        at = text.index(part)
        raise JobFailed(f"{what}: {part!r} is in it: {text[max(0, at - 80) : at + 120]!r}")


def true(right: object, what: str) -> None:
    """*right* is true."""
    if not right:
        raise JobFailed(what)
