"""Older images are made smaller in one step, not one by one (TD-5556).

Over the budget a refusal taught, every image older than the newest two that
the model has answered gets its smaller copy at once. The room this makes
holds many new images, and until it is used up no earlier message changes: the
host's prompt cache matches a prefix. The step decodes many images, so it runs
off the event loop and ends when the turn is stopped. Every loop test uses
MockProvider.
"""

from __future__ import annotations

import asyncio
import copy
import io
import json
import time
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

import pytest
from PIL import Image

from tests.test_image_fit import png_url
from tests.test_loop import wait_for_turn
from tests.test_size_recovery import _config, _refusal, _run, _screenshot_turn, _size_rows, _tier
from tstd import image_fit
from tstd.image_fit import DROPPED_NOTE, KEEP_NEWEST, image_bytes
from tstd.mock import MockProvider, Script
from tstd.protocol import TurnComplete
from tstd.provider import ChatCompletionRequest, ProviderError, StreamChunk
from tstd.session import QueuedUserMessage, Session
from tstd.size_recovery import LEARNED_SHARE
from tstd.tools.pictures import LARGE


def _page_png() -> bytes:
    """A picture whose smaller copy is far smaller, as a real screenshot's is.

    Just small enough that a tool's result carries it as it came (TD-5595).
    """
    out = io.BytesIO()
    Image.effect_noise((900, 450), 2).save(out, format="PNG")
    assert len(out.getvalue()) < LARGE
    return out.getvalue()


def _with_shots(session: Session, count: int) -> None:
    """An earlier turn of *session* that read *count* different full-size screenshots."""
    messages = _screenshot_turn(count, png_url())
    for message in messages:
        if isinstance(message.content, list):
            message.content[1] = {"type": "image_url", "image_url": {"url": png_url(_page_png())}}
    session.conversation.extend(messages)


class _Wire(MockProvider):
    """MockProvider that keeps each request's messages as the body carried them."""

    def __init__(self, scripts: list[Script]) -> None:
        super().__init__(sequences={"gateway-model": scripts})
        self.sent: list[list[str]] = []
        self.sizes: list[int] = []

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        self.sent.append([json.dumps(message) for message in request.to_dict()["messages"]])
        self.sizes.append(image_bytes(request.messages))
        async for item in super().chat_completion_stream(request):
            yield item

    def rewritten(self) -> list[int]:
        """The requests that changed a message the request before them had sent."""
        return [
            index
            for index in range(1, len(self.sent))
            if self.sent[index][: len(self.sent[index - 1])] != self.sent[index - 1]
        ]

    def never_at_full_size(
        self, images: dict[str, bytes], refused: Sequence[int] = ()
    ) -> list[str]:
        """The *images* no request carried as they were, not counting the *refused* requests."""
        taken = [
            message
            for index, sent in enumerate(self.sent)
            if index not in refused
            for message in sent
        ]
        return [
            name
            for name, data in images.items()
            if not any(png_url(data) in message for message in taken)
        ]


async def test_new_screenshots_rarely_change_what_was_sent_before(tmp_path: Path) -> None:
    looks = 12
    for index in range(looks):
        (tmp_path / f"look{index}.png").write_bytes(_page_png())
    mock = _Wire(
        [
            _refusal(),
            *(
                Script(
                    kind="tool_call",
                    tool_name="fs_read",
                    tool_arguments=f'{{"path": "look{index}.png"}}',
                )
                for index in range(looks)
            ),
            Script(kind="stream", content="The page looks right."),
        ]
    )
    session = Session(str(tmp_path))
    _with_shots(session, 8)
    runner = await _run(session, mock, _config(), tmp_path)
    try:
        await session.add_user_message("Look at each page")
        turn = await wait_for_turn(session, 1, 60.0)
    finally:
        await runner.cancel()

    rewritten = mock.rewritten()
    print(f"requests {len(mock.sent)}, earlier messages changed in {len(rewritten)}: {rewritten}")
    assert turn.failed is False
    assert len(mock.sent) >= looks + 2
    budget = session.size_limits.image_budget(_tier())
    assert budget is not None
    assert all(size <= budget for size in mock.sizes[1:])
    # The refusal's own step, then one each time the room is used up. With one
    # image made smaller at a time it was every request with a new screenshot.
    assert rewritten == [1, 5, 9, 13]


def _looks_at(names: list[str]) -> Script:
    """One step of the model that reads these images."""
    return Script(
        kind="tool_call", tool_batch=tuple(("fs_read", json.dumps({"path": n})) for n in names)
    )


async def test_later_refusals_leave_room_for_new_screenshots(tmp_path: Path) -> None:
    looks = {f"look{index}.png": _page_png() for index in range(8)}
    for name, data in looks.items():
        (tmp_path / name).write_bytes(data)
    # The images were too big once; after that it is the text that is too long.
    too_long = _refusal("context_overflow", 400)
    scripts = [_refusal(), too_long]
    for index, name in enumerate(looks):
        scripts += [_looks_at([name]), too_long] if index < 2 else [_looks_at([name])]
    scripts.append(Script(kind="stream", content="The page looks right."))
    refused = [index for index, script in enumerate(scripts) if script.kind == "error"]
    mock = _Wire(scripts)
    session = Session(str(tmp_path))
    _with_shots(session, 8)
    runner = await _run(session, mock, _config(), tmp_path)
    try:
        await session.add_user_message("Look at each page")
        turn = await wait_for_turn(session, 1, 60.0)
    finally:
        await runner.cancel()

    assert turn.failed is False
    assert refused == [0, 1, 3, 5]
    # The model saw each new screenshot as it was read, and none is gone.
    assert mock.never_at_full_size(looks, refused) == []
    assert DROPPED_NOTE not in "".join(mock.sent[-1])
    # Each refusal took a quarter off the budget. A quarter off what the small
    # copies weigh would have left it without room for one full-size screenshot.
    budget = session.size_limits.image_budget(_tier())
    assert budget is not None
    assert budget == pytest.approx(mock.sizes[0] * 0.75**4, abs=4)


async def test_new_images_reach_the_model_at_full_size_however_many_come_at_once(
    tmp_path: Path,
) -> None:
    pages = {f"page{index}.png": _page_png() for index in range(4)}
    for name, data in pages.items():
        (tmp_path / name).write_bytes(data)
    photos = {f"photo{index}.png": _page_png() for index in range(4)}
    attached = [
        {"type": "image_url", "image_url": {"url": png_url(data)}} for data in photos.values()
    ]
    mock = _Wire([_looks_at(list(pages)), Script(kind="stream", content="Done.")])
    session = Session(str(tmp_path))
    _with_shots(session, 8)
    budget = session.size_limits.learn_image_budget(_tier(), image_bytes(session.conversation))
    runner = await _run(session, mock, _config(), tmp_path)
    try:
        await session.add_user_message("Read the four pages")
        await wait_for_turn(session, 1, 60.0)
        await session.add_user_message(
            QueuedUserMessage(
                display="Compare these",
                provider=[{"type": "text", "text": "Compare these"}, *attached],
            )
        )
        turn = await wait_for_turn(session, 2, 60.0)
    finally:
        await runner.cancel()

    assert turn.failed is False
    assert all(size <= budget for size in mock.sizes)
    # Four read in one step, then four attached to one message: the images the
    # model had answered made the room, though four are more than the newest two.
    assert mock.never_at_full_size(pages) == []
    assert mock.never_at_full_size(photos) == []
    # Once the model has answered them they are older images like any other.
    assert not any(png_url(data) in "".join(mock.sent[-1]) for data in pages.values())


async def test_a_stop_ends_the_step_and_leaves_the_images_as_they_were(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages = _screenshot_turn(12, png_url())
    before = copy.deepcopy(messages)
    done: list[str] = []

    def shrink(url: str) -> image_fit.Shrunk:
        done.append(url)
        return image_fit.Shrunk("data:image/jpeg;base64,AAAA", (1400, 700), (1280, 640))

    monkeypatch.setattr(image_fit, "shrink_image_url", shrink)
    fit = await image_fit.fit_images(messages, 1, lambda: len(done) >= 3)
    assert len(done) == 3
    assert not fit.changed
    assert fit.bytes_after == fit.bytes_before == image_bytes(messages)
    # Not a few made smaller and the rest dropped: nothing, or the whole step.
    assert messages == before


class _SlowCopies:
    """Smaller copies that take a tenth of a second each, and are counted."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.made = 0
        self.started = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        monkeypatch.setattr(image_fit, "shrink_image_url", self._shrink)

    def _shrink(self, url: str) -> image_fit.Shrunk:
        self.made += 1
        self._loop.call_soon_threadsafe(self.started.set)
        time.sleep(0.1)
        return image_fit.Shrunk("data:image/jpeg;base64,AAAA", (1400, 700), (1280, 640))


def _images(session: Session) -> list[object]:
    return [m.content for m in session.conversation if isinstance(m.content, list)]


async def _stop_during_the_step(session: Session, copies: _SlowCopies) -> TurnComplete:
    await session.add_user_message("Continue")
    await asyncio.wait_for(copies.started.wait(), 10.0)
    # The event loop is free while the images are worked on: this runs at once.
    await session.stop_turn()
    return await wait_for_turn(session, 1, 2.0)


async def test_stop_works_while_a_refused_request_is_made_smaller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copies = _SlowCopies(monkeypatch)
    mock = _Wire([_refusal(), Script(kind="stream", content="Done.")])
    session = Session(str(tmp_path))
    session.conversation.extend(_screenshot_turn(40, png_url()))
    before = _images(session)
    runner = await _run(session, mock, _config(), tmp_path)
    try:
        turn = await _stop_during_the_step(session, copies)
        await asyncio.sleep(0.3)
    finally:
        await runner.cancel()

    assert turn.failed is False
    assert len(mock.sent) == 1
    assert copies.made < 10
    assert _images(session) == before
    # No row says the request was made smaller and sent again.
    assert _size_rows(session) == []
    # What the refusal taught stays; a stopped step teaches no smaller window.
    assert session.size_limits.image_budget(_tier()) is not None
    assert session.size_limits.windows == {}


async def test_the_request_after_a_stopped_step_takes_the_whole_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copies = _SlowCopies(monkeypatch)
    mock = _Wire([Script(kind="stream", content="Done.")])
    session = Session(str(tmp_path))
    session.conversation.extend(_screenshot_turn(12, png_url()))
    budget = session.size_limits.learn_image_budget(_tier(), image_bytes(session.conversation))
    before = _images(session)
    runner = await _run(session, mock, _config(), tmp_path)
    try:
        await _stop_during_the_step(session, copies)
        # Nothing over the budget went out, and no image changed.
        assert mock.sent == []
        assert _images(session) == before
        copies.made = 0
        await session.add_user_message("Go on")
        turn = await wait_for_turn(session, 2, 15.0)
    finally:
        await runner.cancel()

    assert turn.failed is False
    assert copies.made == 12 - KEEP_NEWEST
    assert mock.sizes[0] <= budget


async def test_stop_works_while_a_message_sent_mid_turn_makes_images_smaller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The images that come with the message put the request over the budget."""
    copies = _SlowCopies(monkeypatch)
    (tmp_path / "notes.txt").write_text("x\n")
    session = Session(str(tmp_path))
    session.conversation.extend(_screenshot_turn(12, png_url()))
    photo = {"type": "image_url", "image_url": {"url": png_url()}}
    room = image_bytes(session.conversation) + len(png_url()) // 2
    session.size_limits.learn_image_budget(_tier(), int(room / LEARNED_SHARE))

    class _SentMeanwhile(_Wire):
        """The person sends a photo while the first reply comes in."""

        async def chat_completion_stream(
            self, request: ChatCompletionRequest
        ) -> AsyncIterator[StreamChunk | ProviderError]:
            if not self.sent:
                message = QueuedUserMessage(
                    display="Look at this", provider=[{"type": "text", "text": "Look"}, photo]
                )
                await session.add_user_message(message, steer=True)
            async for item in super().chat_completion_stream(request):
                yield item

    mock = _SentMeanwhile([_looks_at(["notes.txt"]), Script(kind="stream", content="Done.")])
    runner = await _run(session, mock, _config(), tmp_path)
    try:
        turn = await _stop_during_the_step(session, copies)
        await asyncio.sleep(0.3)
    finally:
        await runner.cancel()

    assert turn.failed is False
    # The first request had room. The one with the photo was still over it, and stayed here.
    assert len(mock.sent) == 1
    assert copies.made < 10
