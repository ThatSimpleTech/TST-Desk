"""Every window's list says when a chat's work begins and when it is over (TD-5570).

A window hears only the chat it shows. For the others it has the list, and work
that ends well leaves no mark there: the row said "Working" until something else
in the list changed.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import ClientConnection

from tests.machine_helpers import eventually, loopback_serve, recv_until, window
from tests.test_dispatch import make_config
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.provider import ChatCompletionRequest, StreamChunk
from tstd.session import Session


class HeldModel(MockProvider):
    """Answers each call once :meth:`answer` has let it."""

    def __init__(self) -> None:
        super().__init__(default=Script(kind="text", content="Done."))
        self.begun = 0
        self._let = asyncio.Semaphore(0)

    def answer(self) -> None:
        self._let.release()

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk]:
        self.begun += 1
        await self._let.acquire()
        async for chunk in super().chat_completion_stream(request):
            yield chunk


@asynccontextmanager
async def _chat_and_other_window(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[HeldModel, Session, ClientConnection]]:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    (work := root / "ws").mkdir()
    model = HeldModel()
    daemon = Daemon(data_dir=root / "data", provider=model)
    daemon.config = make_config()
    task = asyncio.create_task(daemon.run())
    try:
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        raw = await daemon._start_session(str(work))
        assert raw is not None
        session = daemon.session_registry.get(json.loads(raw)["session_id"])
        assert session is not None
        async with window(daemon, ["machines"]) as other:
            yield model, session, other
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


def _at_work(frame: dict[str, Any]) -> bool | None:
    return frame["sessions"][0]["busy"] if frame["type"] == "session_list" else None


async def test_another_window_sees_work_begin_and_end_well(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second message, too, which changes neither the name nor a mark."""
    async with _chat_and_other_window(tmp_path, monkeypatch) as (model, session, other):
        for text in ("one", "two"):
            await session.add_user_message(text)
            await recv_until(other, lambda f: _at_work(f) is True)
            model.answer()
            await recv_until(other, lambda f: _at_work(f) is False)


async def test_a_chat_with_a_message_waiting_stays_at_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _chat_and_other_window(tmp_path, monkeypatch) as (model, session, other):
        await session.add_user_message("one")
        await eventually(lambda: model.begun == 1)
        await session.add_user_message("two")
        await recv_until(other, lambda f: _at_work(f) is True)
        model.answer()
        await eventually(lambda: model.begun == 2)
        shown: list[bool] = []

        def told(frame: dict[str, Any]) -> bool:
            if (busy := _at_work(frame)) is not None:
                shown.append(busy)
            return False

        with pytest.raises(TimeoutError):
            await recv_until(other, told, within=0.5)
        assert False not in shown
        model.answer()
        await recv_until(other, lambda f: _at_work(f) is False)


async def test_another_window_sees_that_a_chat_is_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run left alone ends a moment after its last turn (TD-5569). By the clock the list
    about the end of the work went out in between, and the row stayed "running"."""
    async with _chat_and_other_window(tmp_path, monkeypatch) as (model, session, other):
        await session.add_user_message("one")
        await recv_until(other, lambda f: _at_work(f) is True)
        model.answer()
        await recv_until(other, lambda f: _at_work(f) is False)
        await session.set_state("complete")
        await recv_until(
            other,
            lambda f: f["type"] == "session_list" and f["sessions"][0]["state"] == "complete",
        )


async def test_another_window_sees_that_a_chat_was_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _chat_and_other_window(tmp_path, monkeypatch) as (model, session, other):
        await session.add_user_message("one")
        await eventually(lambda: model.begun == 1)
        await recv_until(other, lambda f: _at_work(f) is True)
        await session.cancel()
        await recv_until(other, lambda f: _at_work(f) is False)
