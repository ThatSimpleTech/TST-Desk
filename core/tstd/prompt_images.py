"""Cap vision parts on the outbound prompt (TD-1730).

A local VLM is often served with ``--limit-mm-per-prompt '{"image":1}'``. A second
``desktop_screenshot`` would otherwise send two ``image_url`` parts and
the host rejects the turn. Keep the newest images; drop older ones in
place. Text of those tool results stays, and a note takes each dropped
image's place: the text beside it may say an image follows (``fs_read``,
TD-5130), and a model told so with nothing there describes what it never
saw.
"""

from __future__ import annotations

from .provider import ChatMessage


def dropped_image_note(max_images: int) -> str:
    """What stands where an image was dropped from the prompt."""
    kept = "no images" if max_images == 0 else f"only the newest {max_images}"
    return (
        f"[Image not shown: this model is sent {kept} per request. "
        "Read or attach it again to see it.]"
    )


def answered_image_note() -> str:
    """What stands where a tool result's image was, once the model has replied to it."""
    return (
        "[Image shown once, in the request right after this result, and not "
        "repeated. Read or attach it again to see it again.]"
    )


def drop_answered_tool_images(messages: list[ChatMessage]) -> int:
    """Replace images in tool results the model has already replied to.

    A tool result's image (``fs_read`` of a screenshot, ``desktop_screenshot``)
    is shown in the request right after it. Once an assistant message follows
    it, every later request carries a fixed note in its place. The image cap
    alone kept the newest image until the next one arrived and then swapped
    it for a note far back in the history, so each new screenshot changed the
    prompt from the previous screenshot onwards and the host read all of that
    again (its prompt cache matches a prefix). Here the change happens once,
    at the tail, and the prefix holds after it. The note is the same on every
    later request, so each request is built the same way.

    Images the person attached (user messages) are left alone. Returns how
    many image parts were replaced.
    """
    last_assistant = max(
        (i for i, message in enumerate(messages) if message.role == "assistant"),
        default=-1,
    )
    replaced = 0
    for index in range(last_assistant):
        message = messages[index]
        content = message.content
        if message.role != "tool" or not isinstance(content, list):
            continue
        images = [p for p in content if isinstance(p, dict) and p.get("type") == "image_url"]
        if not images:
            continue
        texts: list[str] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text")
                if isinstance(text, str):
                    texts.append(text)
        message.content = "\n".join([*texts, answered_image_note()])
        replaced += len(images)
    return replaced


def cap_prompt_images(messages: list[ChatMessage], max_images: int) -> int:
    """Drop oldest ``image_url`` parts so at most *max_images* remain.

    Returns how many image parts were removed. ``max_images < 0`` is a
    no-op (unlimited). ``0`` strips every image.
    """
    if max_images < 0:
        return 0
    slots: list[tuple[int, int]] = []
    for index, message in enumerate(messages):
        content = message.content
        if not isinstance(content, list):
            continue
        for part_index, part in enumerate(content):
            if isinstance(part, dict) and part.get("type") == "image_url":
                slots.append((index, part_index))
    drop = slots if max_images == 0 else slots[:-max_images]
    if not drop:
        return 0
    by_message: dict[int, list[int]] = {}
    for message_index, part_index in drop:
        by_message.setdefault(message_index, []).append(part_index)
    note = {"type": "text", "text": dropped_image_note(max_images)}
    for message_index, part_indexes in by_message.items():
        content = messages[message_index].content
        if not isinstance(content, list):
            continue
        dropped = set(part_indexes)
        keep = [dict(note) if i in dropped else part for i, part in enumerate(content)]
        if all(isinstance(part, dict) and part.get("type") == "text" for part in keep):
            texts = [part.get("text") for part in keep]
            messages[message_index].content = "\n".join(t for t in texts if isinstance(t, str))
        else:
            messages[message_index].content = keep
    return len(drop)
