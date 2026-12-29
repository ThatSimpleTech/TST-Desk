"""Whether a folder takes too long to look through after every command (TD-5585)."""

from __future__ import annotations

#: A look that takes longer than this is not taken again for each command: only what the
#: file tools name is covered then.
SLOW_LOOK_S = 3.0

#: After this many such turns in a row the next one doesn't try again.
_ENOUGH = 2


class Slowness:
    """One slow look takes commands out of the undo for that turn, no longer.

    A computer that was busy for a moment must not cost a project its undo. The next turn
    looks again. After two slow turns in a row it stays so, until the folder is opened anew.
    """

    def __init__(self) -> None:
        self.now = False
        self._turns = 0
        self._last: tuple[str, int] | None = None

    def turn_begins(self) -> None:
        if not self.now:
            self._turns = 0
        elif self._turns < _ENOUGH:
            self.now = False

    def looked(self, turn: tuple[str, int], seconds: float) -> None:
        """A look at everything, in *turn* of a chat. Two chats can work here at a time."""
        self.now = seconds > SLOW_LOOK_S
        if self.now and turn != self._last:
            self._turns += 1
            self._last = turn


__all__ = ["SLOW_LOOK_S", "Slowness"]
