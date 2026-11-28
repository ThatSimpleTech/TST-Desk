"""The chips a user_turn carries for the files a message brought (CHAT-02).

Apart from ``attachments`` because ``protocol`` imports that module.
"""

from __future__ import annotations

from collections.abc import Sequence

from .attachments import DecodedAttachment
from .protocol import TurnAttachment


def turn_attachments(attachments: Sequence[DecodedAttachment]) -> list[TurnAttachment] | None:
    """One chip per accepted file, or None for a message with none."""
    if not attachments:
        return None
    return [TurnAttachment(name=a.name, size=a.size, document=a.document) for a in attachments]
