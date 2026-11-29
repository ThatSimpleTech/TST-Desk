"""Tier routing policy — determines which model handles each turn.

Routing rules (TD-303):
- Brain tier handles the first ``lead_turns`` (default 2) model calls of a chat,
  then worker takes over. The count is kept with the chat, so a restart does
  not hand the chat back to brain (JOURNEY1-10).
- A team with ``brain_every_message`` counts from each message the person
  sends instead: brain opens every message (JOURNEY1-10).
- Validator is invoked on demand only (never scheduled in v0.1).
- Worker may escalate back to brain after ``failure_threshold`` consecutive failures.
- Runtime override via ``set_tier`` persists until changed or cleared.
- Plan mode (TD-4603) forces brain on every turn until cleared. ``set_tier``
  to worker or validator is refused while it is on; ``set_tier("brain")``
  is accepted as a no-op so autonomy revert stays legal.
"""

from __future__ import annotations

from typing import Any, Literal

from .effort import DEFAULT_EFFORT, EFFORT_LEVELS, EffortLevel, is_effort_level

TierName = Literal["brain", "worker", "validator"]
TIER_NAMES: tuple[TierName, ...] = ("brain", "worker", "validator")

LEAD_TURNS_DEFAULT = 2
FAILURE_THRESHOLD_DEFAULT = 3


class PlanModeError(ValueError):
    """``set_tier`` tried to leave brain while plan mode is on."""


class TierRouter:
    """Determines the active model tier for each turn.

    Usage::

        router = TierRouter()
        router.record_turn_start()   # called at the beginning of a turn
        tier = router.active_tier    # "brain" for turns 1-2, "worker" after
        ...
        # After a tool call result:
        router.record_success()      # clears consecutive failure counter
        router.record_failure()      # increments counter; may trigger escalation
    """

    def __init__(
        self,
        lead_turns: int = LEAD_TURNS_DEFAULT,
        failure_threshold: int = FAILURE_THRESHOLD_DEFAULT,
    ) -> None:
        if lead_turns < 1:
            raise ValueError(f"lead_turns must be >= 1, got {lead_turns}")
        if failure_threshold < 1:
            raise ValueError(f"failure_threshold must be >= 1, got {failure_threshold}")

        self._lead_turns = lead_turns
        self._failure_threshold = failure_threshold

        # Internal state
        self._turn_count = 0
        self._consecutive_failures = 0
        self._override: TierName | None = None
        self._last_tier: TierName = "brain"
        self._escalated: bool = False
        # TD-4603: the override is in memory only; revive builds a fresh
        # router. Plan mode is read-only since TD-5123, so the session row
        # keeps it and revive sets it again (Daemon._revive_session).
        self._plan_mode: bool = False
        # The picker's reasoning effort. Persisted on the session row and
        # set again on revive, like plan mode.
        self._effort: EffortLevel = DEFAULT_EFFORT
        # Ultracode (TD-5195): the workflow switch, separate from effort so it
        # works with any level. Persisted with effort and set again on revive.
        self._ultracode: bool = False
        # JOURNEY1-10: the team's "Brain opens every message" switch.
        self._per_message: bool = False

    # ── Public API ─────────────────────────────────────────────────────

    @property
    def active_tier(self) -> TierName:
        """The tier that should handle the current (or next) turn.

        Priority:
        1. Plan mode (forces brain until cleared)
        2. Explicit override (set_tier)
        3. Escalation (worker -> brain after repeated failures)
        4. Lead turns (brain for first N turns)
        5. Default fallback (worker)
        """
        if self._plan_mode:
            return "brain"

        if self._override is not None:
            return self._override

        # Check if we need escalation from worker -> brain
        if self._escalated:
            return "brain"

        # Lead turns use brain
        if self._turn_count < self._lead_turns:
            return "brain"

        # Default to worker
        return "worker"

    @property
    def turn_count(self) -> int:
        """Number of completed turns."""
        return self._turn_count

    @property
    def consecutive_failures(self) -> int:
        """Consecutive failures since last success."""
        return self._consecutive_failures

    @property
    def lead_turns(self) -> int:
        return self._lead_turns

    @property
    def failure_threshold(self) -> int:
        return self._failure_threshold

    def set_per_message(self, on: bool) -> None:
        """Brain opens every message the person sends (a team's choice)."""
        self._per_message = on

    @property
    def per_message(self) -> bool:
        return self._per_message

    def restore_turn_count(self, count: int) -> None:
        """Carry the chat's model-call count across a restart (JOURNEY1-10)."""
        self._turn_count = max(0, count)

    def begin_user_turn(self) -> None:
        """A message from the person starts a turn.

        With ``per_message`` the lead count starts again, so brain opens it;
        otherwise the chat's count goes on.
        """
        if self._per_message:
            self._turn_count = 0

    def record_turn_start(self) -> TierName:
        """Record the start of a new turn.

        Returns the active tier for this turn.

        Must be called before ``record_success`` or ``record_failure`` for
        the turn.
        """
        tier = self.active_tier
        self._last_tier = tier
        self._turn_count += 1

        # If we just served an escalation, reset escalation flag so
        # the next turn goes back to the normal routing.
        if self._escalated:
            self._escalated = False
            self._consecutive_failures = 0

        return tier

    def record_success(self) -> None:
        """Record a successful turn.

        Resets the consecutive failure counter.
        """
        self._consecutive_failures = 0

    def record_failure(self) -> bool:
        """Record a failed turn.

        Returns:
            True if the failure triggered an escalation (worker -> brain),
            False otherwise.
        """
        self._consecutive_failures += 1

        # Escalate if worker is active and failures exceed threshold
        if self._last_tier == "worker" and self._consecutive_failures >= self._failure_threshold:
            self._escalated = True
            return True

        return False

    def set_tier(self, tier: TierName) -> None:
        """Override the active tier. Takes effect on the next turn.

        While plan mode is on, worker and validator are refused. Brain is
        accepted (a no-op for routing) so autonomy revert stays legal.
        """
        if tier not in TIER_NAMES:
            raise ValueError(f"Invalid tier: {tier!r}. Must be one of {TIER_NAMES}")
        if self._plan_mode and tier != "brain":
            raise PlanModeError("Plan mode is on; only the brain tier is allowed")
        self._override = tier

    def set_plan(self, on: bool) -> None:
        """Turn plan mode (brain lock) on or off."""
        self._plan_mode = on

    def set_effort(self, effort: str) -> None:
        """Pick the reasoning effort sent on this session's requests."""
        if not is_effort_level(effort):
            raise ValueError(f"Invalid effort: {effort!r}. Must be one of {EFFORT_LEVELS}")
        self._effort = effort

    def set_fast(self, on: bool, extra_body: dict[str, Any] | None = None) -> None:
        """Fast mode on or off (TD-5176); *extra_body* rides on requests while it is on."""
        self._fast = on
        self._fast_extra_body = dict(extra_body) if on and extra_body else None

    def set_ultracode(self, on: bool) -> None:
        """Ultracode on or off (TD-5195): the session may run workflows of workers."""
        self._ultracode = on

    @property
    def ultracode(self) -> bool:
        """Whether Ultracode is on for this session."""
        return getattr(self, "_ultracode", False)

    @property
    def fast(self) -> bool:
        """Whether Fast is on for this session."""
        return getattr(self, "_fast", False)

    @property
    def fast_extra_body(self) -> dict[str, Any] | None:
        """Request fields Fast adds (an API model's priority flag), or None."""
        return getattr(self, "_fast_extra_body", None)

    @property
    def effort(self) -> EffortLevel:
        """The picked reasoning effort (``medium`` until one is picked)."""
        return self._effort

    def clear_override(self) -> None:
        """Remove a runtime override, returning to normal routing.

        Plan mode is unchanged: clearing a pin cannot drop to worker
        while the lock is on.
        """
        self._override = None

    @property
    def has_override(self) -> bool:
        """Whether a runtime override is active."""
        return self._override is not None

    @property
    def override(self) -> TierName | None:
        """The pinned override tier (TD-1006), or ``None`` when routing
        normally."""
        return self._override

    @property
    def plan_mode(self) -> bool:
        """Whether plan mode is locking every turn to brain (TD-4603)."""
        return self._plan_mode

    def reset(self) -> None:
        """Reset the router to its initial state (for a new session)."""
        self._turn_count = 0
        self._consecutive_failures = 0
        self._override = None
        self._last_tier = "brain"
        self._escalated = False
        self._plan_mode = False

    # ── Serialization / inspection ────────────────────────────────────

    def summary(self) -> dict[str, int | str | bool | None]:
        """Return a snapshot of the router's state for debugging."""
        return {
            "active_tier": self.active_tier,
            "turn_count": self._turn_count,
            "consecutive_failures": self._consecutive_failures,
            "lead_turns": self._lead_turns,
            "failure_threshold": self._failure_threshold,
            "override": self._override,
            "escalated": self._escalated,
            "plan_mode": self._plan_mode,
            "effort": self._effort,
            "ultracode": self.ultracode,
        }
