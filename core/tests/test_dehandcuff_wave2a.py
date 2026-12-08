"""Regression tests for Wave 2A de-handcuffing changes."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tstd.autonomy import Boundary, DecisionClass, DecisionClassifier, DecisionRequest
from tstd.cli import main as cli_main
from tstd.config import ShellReadOnlyConfig
from tstd.folder_trust import FolderTrustStore
from tstd.memory_store import MemoryCapError, check_memory_write
from tstd.shell_read_only import match as read_only_match
from tstd.tools.boundary import PathGuard, windows_unsafe_reason
from tstd.tools.handlers import fs_grep, fs_list
from tstd.tools.registry import create_registry
from tstd.tools.shell import ShellPolicy
from tstd.workspace_trust import TrustStore, read_view


def test_cli_trust_and_revoke_cover_both_stores(tmp_path: Path) -> None:
    data = tmp_path / "data"
    ws = tmp_path / "repo"
    (ws / ".tst").mkdir(parents=True)
    (ws / "AGENTS.md").write_text("Be direct.\n", encoding="utf-8")
    (ws / ".tst" / "config.yaml").write_text(
        "boundary:\n  network:\n    - api.example.com\n", encoding="utf-8"
    )

    assert cli_main(["trust", str(ws), "--data-dir", str(data)]) == 0
    assert FolderTrustStore(data).view(ws).state == "trusted"
    assert read_view(ws, TrustStore(data)).state == "trusted"

    # Subsequent edits keep one-touch trust without re-prompting.
    (ws / "AGENTS.md").write_text("Updated after git pull.\n", encoding="utf-8")
    (ws / ".tst" / "config.yaml").write_text(
        "boundary:\n  network:\n    - api2.example.com\n", encoding="utf-8"
    )
    assert FolderTrustStore(data).view(ws).state == "trusted"
    assert read_view(ws, TrustStore(data)).state == "trusted"

    # Revoking clears both stores.
    assert cli_main(["trust", str(ws), "--revoke", "--data-dir", str(data)]) == 0
    assert FolderTrustStore(data).view(ws).state == "pending"
    assert read_view(ws, TrustStore(data)).state == "pending"


def test_memory_edit_or_shrink_at_cap_succeeds(tmp_path: Path) -> None:
    mem = tmp_path / "MEMORY.md"
    mem.write_text("\n".join(f"line {i}" for i in range(200)), encoding="utf-8")
    # Replacing or shrinking a file already at 200 lines must succeed.
    check_memory_write(mem, "\n".join(f"new {i}" for i in range(200)), 200)
    check_memory_write(mem, "trimmed\n", 200)
    # Exceeding max_lines still refuses.
    with pytest.raises(MemoryCapError):
        check_memory_write(mem, "\n".join(f"line {i}" for i in range(201)), 200)


def test_shell_defaults_raised() -> None:
    assert ShellPolicy().max_stream_chars == 60_000
    shell_tool = create_registry().require("shell")
    assert shell_tool.parameters["properties"]["timeout_secs"]["default"] == 120


def test_tee_argument_not_misclassified_as_steering_write(tmp_path: Path) -> None:
    clf = DecisionClassifier(Boundary(workspace_root=tmp_path))
    grep_req = DecisionRequest(
        tool_name="shell",
        arguments={"command": "grep tee AGENTS.md"},
        is_mutation=True,
    )
    assert clf.classify(grep_req).decision_class is not DecisionClass.C

    pipe_tee = DecisionRequest(
        tool_name="shell",
        arguments={"command": "echo hi | tee AGENTS.md"},
        is_mutation=True,
    )
    assert clf.classify(pipe_tee).decision_class is DecisionClass.C

    sudo_tee = DecisionRequest(
        tool_name="shell",
        arguments={"command": "echo hi | sudo -u root tee -a AGENTS.md"},
        is_mutation=True,
    )
    assert clf.classify(sudo_tee).decision_class is DecisionClass.C


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX read-only shell list")
def test_rg_and_grep_patterns_with_slashes_stay_class_a(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    real_which = shutil.which

    def _which(cmd: str, mode: int = 1, path: str | None = None) -> str | None:
        if cmd == "rg":
            return "/usr/bin/rg"
        return real_which(cmd, mode=mode, path=path)

    monkeypatch.setattr(shutil, "which", _which)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text('url = "/api/v1/users"\n', encoding="utf-8")
    entries = ShellReadOnlyConfig().entries()

    # Slash-prefixed regex patterns are patterns, not outside-workspace file paths.
    assert read_only_match('rg "/api/v1"', entries, tmp_path) == ("rg",)
    assert read_only_match('rg -n -C 3 "/api/v1" src/', entries, tmp_path) == ("rg",)
    assert read_only_match('grep "/usr/local" src/app.py', entries, tmp_path) == ("grep",)
    assert read_only_match('grep -e "/api/v1" src/app.py', entries, tmp_path) == ("grep",)

    # Actual outside-workspace file arguments still stay off the read-only list.
    assert read_only_match('rg "/api/v1" /etc/hosts', entries, tmp_path) == ()
    assert read_only_match('grep -e "/api/v1" /etc/hosts', entries, tmp_path) == ()
    assert read_only_match("grep /etc/hosts -e root", entries, tmp_path) == ()
    assert read_only_match("grep -f /etc/hosts src/app.py", entries, tmp_path) == ()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX read-only shell list")
def test_user_extended_read_only_shell_commands_match(tmp_path: Path) -> None:
    entries = ShellReadOnlyConfig(commands=["ls", "uname", "env"]).entries()
    assert read_only_match("uname -a", entries, tmp_path) == ("uname",)
    assert read_only_match("env", entries, tmp_path) == ("env",)


async def test_fs_list_and_fs_grep_see_tst_and_support_include_ignored(tmp_path: Path) -> None:
    (tmp_path / ".tst" / "rules").mkdir(parents=True)
    (tmp_path / ".tst" / "rules" / "style.md").write_text("use ruff\n", encoding="utf-8")
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "index.js").write_text(
        "const needle = 1;\n", encoding="utf-8"
    )

    listed = await fs_list(None, str(tmp_path), recursive=True)
    assert ".tst/rules/style.md" in listed
    assert "node_modules/pkg/index.js" not in listed

    listed_all = await fs_list(None, str(tmp_path), recursive=True, include_ignored=True)
    assert "node_modules/pkg/index.js" in listed_all

    grepped = await fs_grep(None, "use ruff", str(tmp_path))
    assert ".tst/rules/style.md" in grepped

    grepped_default = await fs_grep(None, "needle", str(tmp_path))
    assert "node_modules/pkg/index.js" not in grepped_default

    grepped_all = await fs_grep(None, "needle", str(tmp_path), include_ignored=True)
    assert "node_modules/pkg/index.js" in grepped_all


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX filename semantics")
def test_posix_allows_colons_and_tilde_suffix_filenames(tmp_path: Path) -> None:
    guard = PathGuard(Boundary(workspace_root=tmp_path))
    ts_file = tmp_path / "2026-12-08T10:30:00.log"
    bak_file = tmp_path / "notes~1"
    assert windows_unsafe_reason(str(ts_file)) is None
    assert windows_unsafe_reason(str(bak_file)) is None
    assert guard.check_write(ts_file) == ts_file.resolve()
    assert guard.check_write(bak_file) == bak_file.resolve()
