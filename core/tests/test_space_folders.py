"""What the closed-off spaces keep on the disk, and the person's keys they cover (TD-5592)."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.spaces import spaces_end as spaces_end
from tests.test_shell_sandbox import needs_bwrap
from tstd.boundary_config import BoundaryConfig
from tstd.sandbox.space_folders import (
    CACHE_ENV,
    clear_out,
    project_folder,
    set_aside,
    space_folders,
    take_away,
)
from tstd.session import Session
from tstd.shell_sandbox import SandboxSection
from tstd.tools import run_shell


@pytest.fixture
def base(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A home folder and a project, not under /tmp: a space has a /tmp of its own."""
    made = Path(tempfile.mkdtemp(prefix="tst-folders-", dir="/var/tmp"))
    (made / "home").mkdir()
    (made / "project").mkdir()
    monkeypatch.setenv("HOME", str(made / "home"))
    yield made
    take_away(made)


def chat(base: Path, name: str = "one") -> Session:
    session = Session(str(base / "project"))
    session.persist_dir = base / "data" / "sessions" / name
    session.boundary_config = BoundaryConfig(sandbox=SandboxSection(enabled=True, network="deny"))
    return session


@needs_bwrap
async def test_npm_reads_its_settings_there_without_the_token(base: Path) -> None:
    theirs = "registry=https://npm.example/\n//npm.example/:_authToken=S3CRET\n_password = S3CRET\n"
    (base / "home/.npmrc").write_text(theirs, encoding="utf-8")
    out = await run_shell(chat(base), "cat ~/.npmrc; echo x >> ~/.npmrc")
    assert "registry=https://npm.example/" in out and "S3CRET" not in out
    assert "Read-only file system" in out
    assert (base / "home/.npmrc").read_text(encoding="utf-8") == theirs


@needs_bwrap
@pytest.mark.parametrize("name", [".ssh", ".pypirc", ".config/git/credentials"])
async def test_a_key_that_is_a_link_is_covered_where_it_lies(base: Path, name: str) -> None:
    key = base / "elsewhere" / "key"
    key.parent.mkdir()
    key.write_text("S3CRET", encoding="utf-8")
    place = base / "home" / name
    place.parent.mkdir(parents=True, exist_ok=True)
    place.symlink_to(key.parent if name == ".ssh" else key)
    out = await run_shell(chat(base), f"cat ~/{name}/key ~/{name}; cat {key}")
    assert "S3CRET" not in out and "Permission denied" in out


@needs_bwrap
async def test_downloads_are_the_projects_and_tmp_is_the_chats(base: Path) -> None:
    one, two = chat(base), chat(base, "two")
    await run_shell(
        one, 'mkdir -p "$npm_config_cache"; echo a > "$npm_config_cache/a"; echo b > /tmp/b'
    )
    assert "a\n" in await run_shell(two, 'cat "$npm_config_cache/a"')
    assert "No such file" in await run_shell(two, "cat /tmp/b")
    assert "b\n" in await run_shell(one, "cat /tmp/b")
    # The person's own caches are not written to.
    assert not (base / "home/.npm").exists()
    await one.close_space()
    folder = project_folder(base / "data", base / "project")
    assert [p.name for p in (folder / "tmp").iterdir()] == [two.scratch_id]
    assert (folder / "caches/npm/a").exists()
    # To close one makes nothing where the app's folder is gone.
    take_away(base / "data")
    await two.close_space()
    assert not (base / "data" / "box").exists()


def test_each_tool_is_told_a_place_in_the_space() -> None:
    places = [value for name, value in CACHE_ENV.items() if name != "UV_LINK_MODE"]
    assert places and all(value.startswith("/tmp/") for value in places)


def test_a_start_clears_what_the_last_engine_left(base: Path) -> None:
    data, home = base / "data", base / "home"
    old, gone_project = base / "project", base / "gone"
    gone_project.mkdir()
    for workspace in (old, gone_project):
        made = space_folders(data, workspace, "one", home)
        (made.tmp / "left").write_text("x", encoding="utf-8")
        deep = made.caches / "go-mod" / "pkg"
        deep.mkdir(parents=True)
        (deep / "file").write_text("x", encoding="utf-8")
        os.chmod(deep, 0o500)  # as Go leaves its downloads
    away = set_aside(data)
    assert not list((data / "box").glob("*/tmp"))
    # A chat that opened a space meanwhile keeps it.
    new = space_folders(data, old, "two", home).tmp
    clear_out(data, away, [old])
    assert new.is_dir() and (space_folders(data, old, "two", home).caches / "go-mod/pkg").is_dir()
    assert not project_folder(data, gone_project).exists()
    assert away is not None and not away.exists()
    assert set_aside(base / "nothing-here") is None


def test_nothing_is_deleted_through_a_link(base: Path) -> None:
    data = base / "data"
    made = space_folders(data, base / "project", "one", base / "home")
    (base / "keep").mkdir()
    (base / "keep/file").write_text("x", encoding="utf-8")
    (made.tmp / "link").symlink_to(base / "keep")
    (made.caches / "link").symlink_to(base / "keep")
    clear_out(data, set_aside(data), [])
    assert (base / "keep/file").read_text(encoding="utf-8") == "x"
    assert not project_folder(data, base / "project").exists()
