"""Send a model's thinking back once its host asks for it (TD-5476).

A host serving a model in thinking mode can refuse a tool step with "The
`reasoning_content` in the thinking mode must be passed back to the API."
From that refusal on, the session sends the model's plaintext thinking
back as ``reasoning_content`` on the tool-call steps it leads to, the way a
tier with ``echo_reasoning`` does (TD-5174): for the running turn only
(TD-5177), for that model, for the rest of the session. The refused call
is sent once more.

While echo is off, each tool-call step's thinking is held here, in memory,
for the running turn only: never sent, never saved, dropped when the turn
ends. The refusal fills it in on the running turn's steps, so the resend
carries every step's thinking, not only those after it.

A tier with ``echo_reasoning: true`` is unchanged, and so is a model whose
host never sends the refusal: the setting's default stays off.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from .config import TierConfig
from .provider import ChatMessage, ToolCall, turn_start_index
from .size_recovery import model_key


@dataclass
class ReasoningEcho:
    """The models this session learned to send thinking back to.

    ``learned`` holds :func:`size_recovery.model_key` for each. ``held``
    maps the first tool-call id of a running-turn step to the thinking
    that led to it, kept while echo was off.
    """

    learned: set[str] = field(default_factory=set)
    held: dict[str, str] = field(default_factory=dict)

    def echoes(self, tier: TierConfig) -> bool:
        """True when *tier*'s model gets its thinking back: set, or learned."""
        return tier.echo_reasoning or model_key(tier) in self.learned

    def learn(self, tier: TierConfig) -> bool:
        """Echo for *tier*'s model from now on. True when that is new."""
        if self.echoes(tier):
            return False
        self.learned.add(model_key(tier))
        return True

    def step(self, tier: TierConfig, thinking: str, calls: Sequence[ToolCall]) -> str | None:
        """The ``reasoning_content`` a tool-call step stores; held instead while echo is off."""
        if not thinking:
            return None
        if self.echoes(tier):
            return thinking
        if calls:
            self.held[calls[0].id] = thinking
        return None

    def fill(self, messages: list[ChatMessage]) -> int:
        """Put the held thinking on the running turn's steps, in place. Returns how many."""
        filled = 0
        for i in range(turn_start_index(messages), len(messages)):
            message = messages[i]
            if message.role != "assistant" or not message.tool_calls or message.reasoning_content:
                continue
            thinking = self.held.get(message.tool_calls[0].id)
            if thinking:
                messages[i] = replace(message, reasoning_content=thinking)
                filled += 1
        self.held.clear()
        return filled

    def end_turn(self) -> None:
        """The turn is over: its held thinking goes (TD-5177)."""
        self.held.clear()
