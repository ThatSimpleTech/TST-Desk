"""A bounded wait keeps every cancel (TD-5571, ``in_time.py``)."""

from __future__ import annotations

import ast
import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

import tstd
from tstd.plan_review import _wait as wait_for_plan
from tstd.questions import _wait as wait_for_answer


def _in_time(work: Awaitable[Any]) -> Awaitable[Any]:
    from tstd.in_time import in_time

    return in_time(work, timeout=30)


@pytest.mark.parametrize(
    "waits",
    [_in_time, lambda fut: wait_for_answer(fut, 30.0), lambda fut: wait_for_plan(fut, 30.0)],
    ids=["in_time", "a question", "a plan"],
)
async def test_a_cancel_that_lands_as_the_work_ends_is_kept(
    waits: Callable[[Any], Any],
) -> None:
    """Python 3.11's own ``wait_for`` gave the result and forgot the cancel."""
    work: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    waiting = asyncio.ensure_future(waits(work))
    for _ in range(3):
        await asyncio.sleep(0)
    work.set_result("the answer")
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting


async def test_a_cancel_that_the_work_takes_for_its_own_is_kept() -> None:
    clearing = asyncio.Event()

    async def work() -> str:
        try:
            return "the answer"
        finally:
            clearing.set()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.sleep(30)

    waiting = asyncio.ensure_future(_in_time(work()))
    await clearing.wait()
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting


async def test_it_gives_the_result_and_what_the_work_raised() -> None:
    from tstd.in_time import in_time

    async def fails() -> None:
        raise ValueError("no")

    assert await in_time(asyncio.sleep(0, "done"), timeout=30) == "done"
    assert await in_time(asyncio.sleep(0, "done"), timeout=None) == "done"
    with pytest.raises(ValueError, match="no"):
        await in_time(fails(), timeout=30)


@pytest.mark.parametrize("seconds", [0.01, 0, -1])
async def test_it_ends_the_work_when_the_time_is_over(seconds: float) -> None:
    from tstd.in_time import in_time

    ended: list[str] = []

    async def work() -> None:
        try:
            await asyncio.sleep(30)
        finally:
            ended.append("cleared up")

    with pytest.raises(TimeoutError):
        await in_time(work(), timeout=seconds)
    assert ended == ["cleared up"]
    task = asyncio.current_task()
    assert task is not None and not task.cancelling()
    kept: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    with pytest.raises(TimeoutError):
        await in_time(asyncio.shield(kept), timeout=seconds)
    assert not kept.cancelled()


def _bare(text: str) -> list[int]:
    """The lines of a program where it waits with ``asyncio``'s own ``wait_for``."""
    tree = ast.parse(text)
    names = {
        name.asname or name.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for name in node.names
        if name.name.split(".")[0] == "asyncio"
    }
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "asyncio":
            lines += [node.lineno for name in node.names if name.name == "wait_for"]
        elif isinstance(node, ast.Attribute) and node.attr == "wait_for":
            of = ast.unparse(node.value)
            lines += [node.lineno] if of in names or of.split(".")[0] in names else []
    return lines


def test_no_module_waits_with_pythons_own_wait_for() -> None:
    """``tstd.in_time.in_time`` is the one bounded wait: use it instead of ``asyncio.wait_for``."""
    engine = Path(tstd.__file__).parent
    found = [
        f"{path.relative_to(engine)}:{line}"
        for path in sorted(engine.rglob("*.py"))
        for line in _bare(path.read_text(encoding="utf-8"))
    ]
    assert found == []


@pytest.mark.parametrize(
    "text",
    [
        "import asyncio\nasyncio.wait_for(x, 1)",
        "import asyncio as aio\nawait_ = aio.wait_for",
        "from asyncio import wait_for",
        "from asyncio.tasks import wait_for as w",
        "import asyncio\nasyncio.tasks.wait_for(x, 1)",
    ],
)
def test_every_way_to_write_it_is_found(text: str) -> None:
    assert _bare(text)
    assert not _bare("import threading\nthreading.Condition().wait_for(ready)")
