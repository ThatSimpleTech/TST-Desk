"""A turn's attached images, judged again once its model is known (TD-5435).

The daemon judges an attached image when the message arrives. A loopback
tier with no ``slug`` (TD-1805) is judged then by the one model its server
listed last time, and its turn learns the model it serves now only when it
starts. If that model has changed to one that does not take images, the
image must not reach it: it comes out of the message, a line says so in its
place, and the turn ends saying why, as the daemon's refusal would have.
"""

from __future__ import annotations

from .attachments import no_vision_words
from .config import ModelConfig, TierConfig
from .model_vision import image_support
from .provider import ChatMessage, turn_start_index


def drop_unsendable_images(
    messages: list[ChatMessage], config: ModelConfig, tier: TierConfig
) -> str | None:
    """Take the running turn's attached images out if *tier* now takes none.

    *tier* is the effective tier the turn starts on, its slug resolved.
    Returns what to tell the person, or ``None`` when nothing was taken.
    """
    index = turn_start_index(messages)
    if index >= len(messages):
        return None
    message = messages[index]
    content = message.content
    if message.role != "user" or not isinstance(content, list):
        return None
    images = [part for part in content if part.get("type") == "image_url"]
    if not images:
        return None
    support = image_support(config, tier)
    if support.on:
        return None
    why, fix = no_vision_words(support.source)
    count = f"{len(images)} attached image{'' if len(images) == 1 else 's'}"
    note = f"[{count} not sent: {why}.]"
    message.content = [
        *(part for part in content if part.get("type") != "image_url"),
        {"type": "text", "text": note},
    ]
    model = f" The model is {tier.slug}." if tier.slug else ""
    return f"The {count} {'was' if len(images) == 1 else 'were'} not sent: {why}.{model} {fix}."
