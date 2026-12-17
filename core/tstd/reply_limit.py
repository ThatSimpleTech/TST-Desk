"""A raised reply limit that worked is kept for the session (TD-5461).

TD-5233 asks once more with a larger ``max_tokens`` when a reply spends
the tier's ``max_output_tokens`` thinking, and TD-5461 does the same for a
tool call cut at the limit. Before TD-5461 the larger limit lasted for
that one call: the next step started at the tier's limit again, hit it
again, and paid for the cut-off call a second time. A long build on a
reasoning model did that six times in one turn.

Now a call at the raised limit that comes back with an answer teaches the
session that this model needs the room. Later calls to the same model on
the same host start at the learned limit, as long as the window has room
for it next to the prompt: the limit shrinks back towards the tier's own
as the prompt grows, and never goes below it. A raised request the host
refuses teaches nothing, and a learned start the host refuses before any
output is forgotten and the call is made again at the tier's limit.

Config is never written. The learned limit lives on the session, as
TD-5456's learned windows do, so a new chat starts from the tier's value.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .config import TierConfig
from .output_cap import reply_room
from .size_recovery import model_key


@dataclass
class ReplyLimits:
    """The raised reply limits that worked in this session.

    ``learned`` maps a model (:func:`size_recovery.model_key`) to the
    largest ``max_tokens`` a call to it succeeded with.
    """

    learned: dict[str, int] = field(default_factory=dict)

    def start(self, tier: TierConfig, prompt_tokens: int, context_window: int) -> int:
        """The ``max_tokens`` the first attempt of a call sends.

        The tier's own limit, unless the session learned a larger one for
        this model. A learned limit is cut to what *context_window* has
        room for next to *prompt_tokens*, and never below the tier's.
        """
        own = tier.max_output_tokens
        learned = self.learned.get(model_key(tier))
        if learned is None or learned <= own:
            return own
        return max(own, min(learned, reply_room(context_window, prompt_tokens)))

    def learn(self, tier: TierConfig, cap: int) -> bool:
        """Keep *cap* for this model when it is larger than what is kept.

        True when the kept limit changed.
        """
        key = model_key(tier)
        if cap <= tier.max_output_tokens or cap <= self.learned.get(key, 0):
            return False
        self.learned[key] = cap
        return True

    def forget(self, tier: TierConfig) -> None:
        """Drop this model's learned limit: its host refused it."""
        self.learned.pop(model_key(tier), None)
