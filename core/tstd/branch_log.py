"""The log of the branch a chat is on (TD-5521, TD-5524).

The log keeps everything that happened, also on branches the person left by
editing an earlier message. How the last job ended and what the person asked for
are read from it, and both are only those of the branch the chat is on.

A chat numbers its turns from the start. A log that lost its oldest events no
longer can until the first branch names one, so what came before that branch is
left out: some of it may be from the branch that was left. Who knows how many
turns came before the log says so (TD-5605).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from functools import cache

from .chat_history import blocked_turns
from .chat_history_rows import typed_text
from .protocol import ConversationReset, DaemonEvent, TurnComplete, UserTurn

#: What was logged from one message to the next, also from one sent while a turn
#: ran: the window and the session number those too.
Turn = list[DaemonEvent]


class _Branches:
    """The turns of the active branch, and of each version left behind."""

    def __init__(self, *, whole: bool, before: int = 0) -> None:
        # One place for each of the turns *before* the log, whose number is known.
        self.turns: list[Turn] = [[] for _ in range(before)]
        # What was logged before the first message, or before the first the log has.
        self.first: Turn = []
        # False until the turns can be numbered.
        self._counted = whole
        # Whether a branch came that could not be numbered: turns were left out.
        self.lost = False
        # Each edited turn's versions, as the session keeps them: every one is
        # the whole chat as it was when that version was last the active one.
        self._versions: dict[int, dict[int, list[Turn]]] = {}
        self._active: dict[int, int] = {}
        # Whether a turn has ended since the last branch: then every edited
        # turn's active version is saved again, as the session does.
        self._ended = False

    def add(self, event: DaemonEvent, *, starts: bool) -> None:
        if starts:
            self.turns.append([])
        (self.turns[-1] if self.turns else self.first).append(event)
        self._ended = self._ended or isinstance(event, TurnComplete)

    def reset(self, event: ConversationReset) -> None:
        at = max(event.user_index, 0)
        if not self._counted:
            # The turn that was edited is one of them: any before it is a loss.
            self.lost = at > 0 and (len(self.turns) > 1 or bool(self.first))
            self.turns, self.first, self._counted = [[] for _ in range(at)], [], True
        for turn, version in self._active.items():
            if self._ended or turn == at:
                self._versions[turn][version] = list(self.turns)
        self._ended = False
        if event.user_turns is None:
            # Edited. The second version is the first the session knows of: a
            # restart forgets the ones before.
            if event.sibling_count <= 2:
                self._versions[at] = {0: list(self.turns)}
            del self.turns[at:]
        else:
            known = self._versions.setdefault(at, {}).get(event.sibling_index)
            self.turns = list(known) if known is not None else self._named(event, at)
        self._versions.setdefault(at, {})
        self._active[at] = event.sibling_index
        if self.turns:
            self.turns[-1] = list(self.turns[-1])  # the version keeps its own

    def _named(self, event: ConversationReset, at: int) -> list[Turn]:
        """A version from before a restart: only its first message is named."""
        # The parts of a message with a picture are joined by one newline, and a
        # note is found after a blank line.
        text = typed_text(event.content.replace("\n", "\n\n"))
        said = UserTurn(session_id=event.session_id, turn_id="", content=text, seq=event.seq)
        after = (event.user_turns or 0) - at - 1
        return [*self.turns[:at], [said], *([] for _ in range(after))]


@cache
def _names_helper(kind: type[DaemonEvent]) -> bool:
    """Whether events of this *kind* can name the helper they are about."""
    return "worker_id" in kind.model_fields


def branch_events(events: Sequence[DaemonEvent]) -> list[DaemonEvent]:
    """What *events* hold of the branch the chat is on, oldest first.

    Without what helpers did, and without messages a hook kept from the model.
    """
    return counted_branch(events, None)[0]


def counted_branch(
    events: Sequence[DaemonEvent], before: int | None
) -> tuple[list[DaemonEvent], bool]:
    """``branch_events`` of a log that begins after *before* turns, None when that is not
    known; and whether turns had to be left out for want of the number."""
    if not events or events[0].seq == 1:
        before = 0
    blocked = blocked_turns(events)
    own = [
        event
        for at, event in enumerate(events)
        if at not in blocked
        and not (_names_helper(type(event)) and getattr(event, "worker_id", None) is not None)
    ]
    # Most chats have one branch: then that is all there is to it.
    if not any(isinstance(event, ConversationReset) for event in own):
        return own, False
    branches = _Branches(whole=before is not None, before=before or 0)
    for event in own:
        if isinstance(event, ConversationReset):
            branches.reset(event)
        else:
            branches.add(event, starts=isinstance(event, UserTurn))
    kept = [event for turn in (branches.first, *branches.turns) for event in turn]
    return kept, branches.lost


def ended_job(event: DaemonEvent) -> bool:
    """Whether *event* is the end of a job: a turn that only answered has no outcome."""
    return isinstance(event, TurnComplete) and event.outcome is not None


def jobs(events: Iterable[DaemonEvent]) -> list[list[DaemonEvent]]:
    """A branch's *events* cut after each job's end; the last piece is what came since."""
    pieces: list[list[DaemonEvent]] = [[]]
    for event in events:
        pieces[-1].append(event)
        if ended_job(event):
            pieces.append([])
    return pieces
