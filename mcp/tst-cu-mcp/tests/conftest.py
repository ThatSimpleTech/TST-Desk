"""Shared test isolation for the tst-cu-mcp suite."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tst_cu_mcp.overlay import NullOverlay, reset_overlay, set_overlay
from tst_cu_mcp.server import INTERNAL_ENV


@pytest.fixture(autouse=True)
def isolate_overlay() -> Iterator[None]:
    """No test may spawn the real-display glow helper.

    The overlay degrades to a no-op on failure by design, but its success
    path launches an AppKit child process — exactly what a unit suite must
    never do (and CI certainly cannot). Tests that exercise overlay behavior
    install their own fake with :func:`tst_cu_mcp.overlay.set_overlay` after
    this fixture runs; :func:`reset_overlay` restores normal resolution.
    """
    set_overlay(NullOverlay())
    yield
    reset_overlay()


@pytest.fixture(autouse=True)
def hide_internal_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default every test to the surface a model sees.

    ``TST_CU_MCP_INTERNAL`` is the daemon's own flag. A developer who exports it
    would otherwise get a different tool list from the one CI asserts; the tests
    that mean to be the daemon set it themselves.
    """
    monkeypatch.delenv(INTERNAL_ENV, raising=False)


@pytest.fixture(autouse=True)
def isolate_policy_file(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No test may read the developer's own ~/.tst-cu-mcp/config.yaml.

    The policy is read from the file on every call now (CU-01), so a machine
    with computer use Off would fail every actuation test. Each test starts
    with no file (permissive defaults) and an empty read cache.
    """
    from tst_cu_mcp import safety

    monkeypatch.setenv("TST_CU_MCP_CONFIG", str(tmp_path_factory.mktemp("policy") / "config.yaml"))
    monkeypatch.setattr(safety, "_file_cache", None)


@pytest.fixture(autouse=True)
def isolate_takeover(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test may start a real input watcher, and none inherits another's frames.

    An action arms takeover, and on a Linux X11 runner that would open the
    real display's input. Tests that exercise the watcher pass a fake source.
    """
    from tst_cu_mcp import frames, takeover

    takeover.reset()
    frames.reset()
    monkeypatch.setattr(takeover, "_source_factory", lambda: None)
    yield
    takeover.reset()
    frames.reset()
