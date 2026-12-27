"""A turn that ran without the project's own files says so (TD-5529)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import make_shell_dispatcher
from tstd import folder_trust
from tstd.folder_trust import FolderTrustStore
from tstd.mock import MockProvider, Script
from tstd.protocol import TurnComplete
from tstd.router import TierRouter
from tstd.session import Session


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FolderTrustStore:
    made = FolderTrustStore(tmp_path / "data")
    monkeypatch.setattr(folder_trust, "_store", made)
    return made


def _project(tmp_path: Path, *files: str) -> Path:
    folder = tmp_path / "project"
    for name in files or ("AGENTS.md",):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Be brief.\n", encoding="utf-8")
    folder.mkdir(exist_ok=True)
    return folder


def test_names_the_files_until_the_folder_is_trusted(
    store: FolderTrustStore, tmp_path: Path
) -> None:
    project = _project(tmp_path, "AGENTS.md", ".tst/rules/a.md", ".tst/rules/b.md")
    assert folder_trust.not_loaded(project) == "AGENTS.md and 2 more"
    store.decide(project, False)
    assert folder_trust.not_loaded(project) == "AGENTS.md and 2 more"
    store.decide(project, True)
    assert folder_trust.not_loaded(project) is None


def test_nothing_to_say_without_files_or_without_a_store(
    store: FolderTrustStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert folder_trust.not_loaded(empty) is None
    project = _project(tmp_path)
    assert folder_trust.not_loaded(project) == "AGENTS.md"
    monkeypatch.setattr(folder_trust, "_store", None)
    assert folder_trust.not_loaded(os.fspath(project)) is None


async def test_each_turn_says_what_it_started_without(
    store: FolderTrustStore, tmp_path: Path
) -> None:
    """The turn's own start counts: trusting the folder shows from the next turn on."""
    project = _project(tmp_path)
    session = Session(str(project))
    dispatcher = make_shell_dispatcher(project)
    mock = MockProvider(sequences={"test-brain": [Script(kind="text", content="Hi.")] * 2})
    config = make_config()
    runner = await start_loop(
        session, TierRouter(lead_turns=80), mock, config, dispatcher.registry, dispatcher
    )
    await session.add_user_message("Hello.")
    await wait_for_turn(session, 1)
    store.decide(project, True)
    await session.add_user_message("Hello again.")
    await wait_for_turn(session, 2)
    ended = [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]
    await runner.cancel()
    assert [e.not_loaded for e in ended] == ["AGENTS.md", None]
