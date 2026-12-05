"""Keep at most N images on the outbound prompt (TD-1730)."""

from __future__ import annotations

import copy

from tstd.prompt_images import cap_prompt_images, dropped_image_note
from tstd.provider import ChatMessage


def _shot(n: int) -> ChatMessage:
    return ChatMessage(
        role="tool",
        tool_call_id=f"c{n}",
        content=[
            {"type": "text", "text": f'{{"width": {n}}}'},
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,AAA{n}"},
            },
        ],
    )


def test_keeps_only_the_newest_image() -> None:
    messages = [
        ChatMessage(role="system", content="sys"),
        ChatMessage(role="user", content="go"),
        _shot(1),
        _shot(2),
    ]
    dropped = cap_prompt_images(messages, 1)
    assert dropped == 1
    assert messages[2].content == '{"width": 1}\n' + dropped_image_note(1)
    assert isinstance(messages[3].content, list)
    assert messages[3].content[1]["type"] == "image_url"


def test_zero_strips_all_images() -> None:
    messages = [_shot(1), _shot(2)]
    assert cap_prompt_images(messages, 0) == 2
    assert messages[0].content == '{"width": 1}\n' + dropped_image_note(0)
    assert messages[1].content == '{"width": 2}\n' + dropped_image_note(0)


def test_negative_is_unlimited() -> None:
    messages = [_shot(1), _shot(2)]
    assert cap_prompt_images(messages, -1) == 0
    assert isinstance(messages[0].content, list)
    assert isinstance(messages[1].content, list)


def test_a_dropped_image_leaves_a_note_where_the_text_promised_it() -> None:
    """fs_read says "It follows as an image"; with the image gone, say so."""
    messages = [_shot(1), _shot(2)]
    cap_prompt_images(messages, 1)
    first = messages[0].content
    assert isinstance(first, str)
    assert "Image not shown" in first and "newest 1" in first


def _reply(n: int) -> ChatMessage:
    return ChatMessage(role="assistant", content=f"looked {n}")


def test_an_answered_tool_image_becomes_a_fixed_note() -> None:
    from tstd.prompt_images import answered_image_note, drop_answered_tool_images

    messages = [ChatMessage(role="user", content="go"), _shot(1), _reply(1), _shot(2)]
    assert drop_answered_tool_images(messages) == 1
    assert messages[1].content == '{"width": 1}\n' + answered_image_note()
    # The newest result has no reply yet: its image is still sent.
    assert isinstance(messages[3].content, list)
    assert messages[3].content[1]["type"] == "image_url"


def test_the_prefix_holds_from_one_request_to_the_next() -> None:
    """Each request is the stored turn so far, prepared the same way: once an
    image has been answered, later requests start with the same messages."""
    from tstd.prompt_images import drop_answered_tool_images

    def prepared(history: list[ChatMessage]) -> list[str]:
        messages = copy.deepcopy(history)
        drop_answered_tool_images(messages)
        cap_prompt_images(messages, 1)
        return [repr(m) for m in messages]

    history = [ChatMessage(role="user", content="go"), _shot(1), _reply(1)]
    before = prepared(history)
    history += [_shot(2), _reply(2), _shot(3)]
    after = prepared(history)
    assert after[: len(before)] == before


def test_attached_images_are_not_touched() -> None:
    from tstd.prompt_images import drop_answered_tool_images

    attached = ChatMessage(
        role="user",
        content=[
            {"type": "text", "text": "this one"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,QQ"}},
        ],
    )
    messages = [attached, _reply(1)]
    assert drop_answered_tool_images(messages) == 0
    assert isinstance(messages[0].content, list)
