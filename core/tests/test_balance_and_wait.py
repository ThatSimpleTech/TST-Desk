"""One account out of credit, another model's server down: the turn waits.

A server may come back and an empty account does not fill up by itself, so the
turn waits for the server and asks each model again from there. It ends with
its card only when every model of the tier is out of credit.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.test_backup_endpoints import (
    BACKUP,
    BACKUP_TIER,
    PRIMARY,
    Script,
    _answer,
    _config,
    _Endpoints,
    _one_turn,
    _Run,
    _tool_call,
)
from tests.test_balance_backup import _empty, _runs_dry
from tests.test_dispatch import make_registry_and_dispatcher
from tstd import server_wait
from tstd.protocol import AssistantRetract, ProviderRetry

pytestmark = pytest.mark.server_wait


@pytest.fixture(autouse=True)
def _short(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_wait, "FIRST_WAIT", 0.02)
    monkeypatch.setattr(server_wait, "LONGEST_WAIT", 0.02)


def _down_until(back: int, text: str) -> Script:
    """A server that answers its *back*-th request."""
    return lambda n: (
        _answer(text)
        if n >= back
        else httpx.Response(503, json={"error": {"message": "loading model"}})
    )


def _waits(run: _Run) -> list[Any]:
    return [e for e in run.of(ProviderRetry) if e.waiting is not None]


async def test_the_own_server_is_waited_for_while_the_backups_account_is_empty(
    tmp_path: Path,
) -> None:
    run, endpoints, turn = await _one_turn(
        tmp_path,
        {PRIMARY: _down_until(4, "Mine."), BACKUP: _empty()},
        _config(BACKUP_TIER, retries=1),
    )

    assert not turn.failed
    assert run.shown() == "Mine."
    # Two tries at first, then one each time the wait is over.
    assert [host for host, _ in endpoints.hits] == [
        "primary.local",
        "primary.local",
        "backup.local",
        "primary.local",
        "backup.local",
        "primary.local",
    ]
    # The chat says which server it waits for, not which account is empty.
    waits = _waits(run)
    assert [e.code for e in waits] == ["service_unavailable"] * 2
    assert "loading model" in waits[0].waiting.failure


async def test_the_backups_server_is_waited_for_while_the_own_account_is_empty(
    tmp_path: Path,
) -> None:
    run, endpoints, turn = await _one_turn(
        tmp_path,
        {PRIMARY: _empty(), BACKUP: _down_until(4, "From the backup.")},
        _config(BACKUP_TIER, retries=1),
    )

    assert not turn.failed
    assert run.shown() == "From the backup."
    # The empty account gets one request per try, in case it was topped up.
    assert (endpoints.count(PRIMARY), endpoints.count(BACKUP)) == (3, 4)
    assert [e.code for e in _waits(run)] == ["service_unavailable"] * 2


async def test_an_account_that_runs_dry_later_in_the_turn_waits_for_the_own_server(
    tmp_path: Path,
) -> None:
    """The backup took over from a down server, worked, and then ran out."""
    registry, dispatcher = make_registry_and_dispatcher()
    replies = iter([_tool_call("hi")])
    endpoints = _Endpoints(
        {
            PRIMARY: _down_until(3, "Mine again."),
            BACKUP: lambda n: next(replies, None) or _runs_dry(n),
        }
    )
    run = _Run(
        tmp_path,
        endpoints,
        _config(BACKUP_TIER, retries=1),
        registry=registry,
        dispatcher=dispatcher,
    )
    try:
        turn = await run.send("fix it")
    finally:
        await run.close()

    assert not turn.failed
    # What the backup had begun to write is off the chat.
    assert run.shown() == "Mine again."
    assert len(run.of(AssistantRetract)) == 1
    assert len(_waits(run)) == 1


@pytest.mark.parametrize("backup", [None, _empty(403)], ids=["no-backup", "both-empty"])
async def test_an_empty_account_alone_is_not_waited_for(
    tmp_path: Path, backup: Script | None
) -> None:
    scripts = {PRIMARY: _empty()} if backup is None else {PRIMARY: _empty(), BACKUP: backup}
    config = _config(retries=1) if backup is None else _config(BACKUP_TIER, retries=1)
    run, endpoints, turn = await _one_turn(tmp_path, scripts, config)

    assert (turn.failed, turn.error_code) == (True, "insufficient_credits")
    assert len(endpoints.hits) == len(scripts)
    assert _waits(run) == []


@pytest.mark.parametrize("backup", [None, _empty(403)], ids=["no-backup", "both-empty"])
@pytest.mark.parametrize("cut", [False, True], ids=["refused", "mid-reply"])
async def test_an_account_found_empty_ends_the_wait_at_once(
    tmp_path: Path, backup: Script | None, cut: bool
) -> None:
    """The server is back, and the account behind it has nothing left."""
    empty = _runs_dry if cut else _empty()

    def comes_back(n: int) -> Any:
        return empty(n) if n >= 3 else _down_until(99, "")(n)

    scripts = {PRIMARY: comes_back} if backup is None else {PRIMARY: comes_back, BACKUP: backup}
    config = _config(retries=1) if backup is None else _config(BACKUP_TIER, retries=1)
    run, endpoints, turn = await _one_turn(tmp_path, scripts, config)

    code = "stream_interrupted" if cut and backup is None else "insufficient_credits"
    assert (turn.failed, turn.error_code) == (True, code)
    assert len(_waits(run)) == 1
    assert [host for host, _ in endpoints.hits].count("primary.local") == 3
