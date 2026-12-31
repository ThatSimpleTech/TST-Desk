"""The look at an unattended run's last steps (TD-710, dev build).

It judges whether the run is making measurable progress toward the charter
objective.  It was the fifth breaker; since TD-5593 its "no" stops nothing and
goes to the agent alone.  It is inert without a backend, on a failed or
low-confidence judgment, and for interactive sessions.
"""

from __future__ import annotations

from pathlib import Path

from tests.test_autonomy_loop import _wire_autonomy, make_charter
from tests.test_checkpoint import make_repo
from tstd.autonomy import ScriptedJudgmentBackend, ideal_judgment
from tstd.autonomy.breakers import STEPS_LEAD_NOWHERE, look_at_last_steps
from tstd.autonomy.runner import advance_autonomy
from tstd.session import Session


def _no(confidence: float = 0.95) -> object:
    return ideal_judgment("no", confidence)


def _yes(confidence: float = 0.95) -> object:
    return ideal_judgment("yes", confidence)


def _autonomy_session(workspace: Path) -> Session:
    session = Session(str(workspace))
    session.autonomy = True
    session.charter = make_charter()
    return session


class TestLookAtLastSteps:
    async def test_tells_after_limit_consecutive_no_and_counts_anew(self, tmp_path: Path) -> None:
        session = _autonomy_session(tmp_path)
        backend = ScriptedJudgmentBackend([_no(), _no(), _no()])  # type: ignore[list-item]
        assert await look_at_last_steps(session, backend) == ""
        assert await look_at_last_steps(session, backend) == ""
        assert await look_at_last_steps(session, backend) == STEPS_LEAD_NOWHERE.format(steps=3)
        assert session.semantic_no_progress_streak == 0

    async def test_progress_resets_the_streak(self, tmp_path: Path) -> None:
        session = _autonomy_session(tmp_path)
        backend = ScriptedJudgmentBackend([_no(), _yes(), _no(), _no()])  # type: ignore[list-item]
        for _ in range(4):
            assert await look_at_last_steps(session, backend) == ""
        assert session.semantic_no_progress_streak == 2

    async def test_inert_without_backend(self, tmp_path: Path) -> None:
        session = _autonomy_session(tmp_path)
        assert await look_at_last_steps(session, None) == ""
        assert session.semantic_no_progress_streak == 0

    async def test_inert_for_interactive_sessions(self, tmp_path: Path) -> None:
        session = Session(str(tmp_path))  # autonomy off
        backend = ScriptedJudgmentBackend([_no()])  # type: ignore[list-item]
        assert await look_at_last_steps(session, backend) == ""
        assert backend.questions == []

    async def test_inert_on_failed_judgment(self, tmp_path: Path) -> None:
        session = _autonomy_session(tmp_path)
        backend = ScriptedJudgmentBackend()  # empty script → failed judgment
        for _ in range(5):
            assert await look_at_last_steps(session, backend) == ""
        assert session.semantic_no_progress_streak == 0

    async def test_inert_on_low_confidence(self, tmp_path: Path) -> None:
        session = _autonomy_session(tmp_path)
        backend = ScriptedJudgmentBackend([_no(0.3), _no(0.3), _no(0.3)])  # type: ignore[list-item]
        for _ in range(3):
            assert await look_at_last_steps(session, backend, threshold=0.6) == ""
        assert session.semantic_no_progress_streak == 0

    async def test_raising_backend_says_nothing(self, tmp_path: Path) -> None:
        class _Boom:
            @property
            def name(self) -> str:
                return "boom"

            async def judge(self, _question: object) -> object:
                raise RuntimeError("down")

        session = _autonomy_session(tmp_path)
        assert await look_at_last_steps(session, _Boom()) == ""  # type: ignore[arg-type]


class TestRunnerIntegration:
    async def test_the_run_goes_on_and_only_the_agent_is_told(self, tmp_path: Path) -> None:
        """TD-5593: it stopped the run at the third."""
        repo = make_repo(tmp_path)
        session = Session(str(repo))
        notified = _wire_autonomy(session, make_charter(max_iterations=8))
        session.judgment_backend = ScriptedJudgmentBackend(  # type: ignore[arg-type]
            [_no()] * 7
        )
        steps = []
        for _ in range(7):
            assert await advance_autonomy(session) is True
            steps.append(session._user_message_queue.get_nowait())
        note = STEPS_LEAD_NOWHERE.format(steps=3)
        assert [n for n, step in enumerate(steps, 1) if note in step.provider] == [3, 6]
        assert all(note not in step.display for step in steps)
        assert session.autonomy_stop_reason is None and notified == []
        assert list(session.event_log.all_events) == []

    async def test_runner_uses_the_configured_threshold(self, tmp_path: Path) -> None:
        """The look reads session.judgment_threshold, not the 0.6 default."""
        repo = make_repo(tmp_path)
        session = Session(str(repo))
        _wire_autonomy(session, make_charter(max_iterations=8))
        session.judgment_threshold = 0.9
        session.judgment_backend = ScriptedJudgmentBackend(  # type: ignore[arg-type]
            [_no(0.7), _no(0.7), _no(0.7)]
        )
        # 0.7 confidence is below the configured 0.9: three "no" answers
        # are all inert, and the run continues to the next turn.
        assert await advance_autonomy(session) is True
        assert await advance_autonomy(session) is True
        assert await advance_autonomy(session) is True
        assert session.autonomy_stop_reason is None
        assert session.semantic_no_progress_streak == 0

    async def test_runner_without_backend_never_judges(self, tmp_path: Path) -> None:
        repo = make_repo(tmp_path)
        session = Session(str(repo))
        _wire_autonomy(session, make_charter(max_iterations=1))
        # No judgment_backend: the run ends on the iteration cap, and the
        # look at the last steps never runs.
        assert await advance_autonomy(session) is False
        assert session.autonomy_stop_reason is not None
        assert "iteration cap" in session.autonomy_stop_reason
        assert session.semantic_no_progress_streak == 0
