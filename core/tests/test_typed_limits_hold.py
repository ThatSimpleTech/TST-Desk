"""A limit that the person typed holds where nothing is asked (TD-5593).

"Work freely", and "Ask me once, at the end", say who is asked; neither is the switch for
all chats, which lifts the limits. Every way a chat spends reads them: its own calls, a
helper's (``test_chat_permissions_who.py``), a stronger model asked for advice, and a page
read by the worker model.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from tests.test_cap_enforcement import _Cost, make_echo_session, wait_for_state
from tests.test_consult import QUESTION, _config, _worker_session
from tests.test_dispatch import make_config, start_loop
from tstd.boundary_config import BoundaryConfig, CapsSection
from tstd.mock import MockProvider, Script
from tstd.protocol import SessionState
from tstd.router import TierRouter
from tstd.session import Session
from tstd.tools.consult import handle_consult
from tstd.tools.results import HandlerRefusal
from tstd.tools.web_extract import extract_answer
from tstd.tools.web_page import FetchedPage


@pytest.mark.parametrize("permissions", ["free", "at_end"])
@pytest.mark.parametrize(
    ("limit", "reason", "calls"),
    [
        ({"spend_usd": 0.0}, "spend cap exceeded", 0),
        ({"wall_clock_hours": 0.0}, "wall-clock cap exceeded", 0),
        ({"max_iterations": 1}, "iteration cap exceeded", 1),
        (None, "earlier spend", 0),
    ],
)
async def test_the_chats_own_calls(
    tmp_path: Path, limit: dict[str, float] | None, reason: str, calls: int, permissions: str
) -> None:
    caps = CapsSection.model_validate(limit or {})
    session, dispatcher = make_echo_session(tmp_path, BoundaryConfig(caps=caps))
    session.permissions = "free" if permissions == "free" else "at_end"
    dispatcher.works_freely_fn = lambda: permissions == "free"
    dispatcher.skip_all_fn = lambda: False
    if limit is None:

        async def unreadable() -> None:
            raise RuntimeError("no spend log")

        session.prior_spend_loader = unreadable  # type: ignore[assignment]
    again = Script(kind="tool_call", tool_name="echo", tool_arguments='{"message": "hi"}')
    mock = MockProvider(default=again)
    runner = await start_loop(
        session, TierRouter(lead_turns=3), mock, make_config(), None, dispatcher
    )
    try:
        await session.add_user_message("go")
        await wait_for_state(session, "paused", 10.0)
        states = [e for e in session.event_log.all_events if isinstance(e, SessionState)]
        assert reason in (states[-1].reason or "")
        # Beside the chat's own there is the small one that classes what a tool did.
        own = [c for c in mock.calls if "You answer one check" not in str(c.messages[0].content)]
        assert len(own) == calls
    finally:
        await runner.cancel()


async def _advice(session: Session) -> str:
    return await handle_consult(session=session, question=QUESTION)


async def _page(session: Session) -> str:
    return await extract_answer(session, FetchedPage("https://a.example", "Text."), "What?", 0)


@pytest.mark.parametrize("spends", [_advice, _page])
async def test_what_a_free_chat_asks_beside_its_own_calls(
    tmp_path: Path, spends: Callable[[Session], Awaitable[str]]
) -> None:
    mock = MockProvider(default=Script(kind="text", content="It is a sentence."))
    session = _worker_session(tmp_path, mock, _config())
    session.boundary_config = BoundaryConfig(caps=CapsSection(spend_usd=1.0))
    session.cost_tracker = _Cost()  # type: ignore[assignment]
    dispatcher = session.delegate_runtime.dispatcher
    dispatcher.works_freely_fn = lambda: True
    dispatcher.skip_all_fn = lambda: False
    with pytest.raises(HandlerRefusal, match="cap"):
        await spends(session)
    assert mock.calls == []
