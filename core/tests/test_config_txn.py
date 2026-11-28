"""The second review of TD-5381: shapes the line finder must handle, and what it refuses."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tstd.config import ConfigError
from tstd.config_txn import shared_on_path, stray_paths, unshare
from tstd.config_write import shared_with


def _same(a: str, b: str) -> bool:
    return yaml.safe_load(a) == yaml.safe_load(b)


def test_a_merge_list_is_a_share_and_is_split() -> None:
    text = (
        "presets:\n  main:\n    brain: &a\n      slug: m/x\n"
        "    worker:\n      <<: [*a]\n      slug: m/y\n    validator: *a\n"
    )
    out = unshare(text, ("presets", "main", "brain"))
    assert _same(out, text)
    assert "*a" not in out
    assert shared_on_path(out, ("presets", "main", "brain")) == []


def test_the_alias_lines_own_comment_survives_the_split() -> None:
    text = (
        "presets:\n  main:\n    brain: &a\n      slug: m/x\n    worker: *a  # same model as brain\n"
    )
    out = unshare(text, ("presets", "main", "worker"))
    assert "# same model as brain" in out
    assert _same(out, text)


def test_a_list_item_shared_through_an_anchor_is_refused_plainly() -> None:
    text = (
        "presets:\n  main:\n    brain: &a\n      slug: m/x\n"
        "    worker:\n      <<: *a\n      fallbacks:\n        - &fb\n          slug: f/2\n"
        "    validator:\n      slug: m/z\n      fallbacks:\n        - *fb\n"
    )
    with pytest.raises(ConfigError, match="list item"):
        unshare(text, ("presets", "main", "brain"))


def test_a_plain_role_beside_a_merge_is_not_marked_shared() -> None:
    text = (
        "presets:\n  main:\n    brain: &a\n      slug: m/x\n"
        "    worker:\n      <<: *a\n      slug: m/y\n    validator:\n      slug: m/z\n"
    )
    assert shared_with(text, "main", "validator") == []
    assert shared_with(text, "main", "brain") == ["main.worker"]


def test_a_broken_new_text_is_a_config_error_not_a_yaml_one() -> None:
    with pytest.raises(ConfigError):
        stray_paths("presets: {}\n", "presets: [unclosed\n", [("presets",)])


def test_windows_line_endings_are_kept(tmp_path: Path) -> None:
    from tests.test_config_write_safety import ANCHORED
    from tstd.config_write import save_tier_slug

    path = tmp_path / "config.yaml"
    path.write_bytes(ANCHORED.replace("\n", "\r\n").encode())
    save_tier_slug("team", "worker", "renamed", path)
    data = path.read_bytes()
    assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")


DOCS = "presets:\n  main:\n    brain: &a\n      slug: m/x\n    worker: *a\n    validator: *a\n"


def test_every_role_in_the_docs_shape_is_marked_shared() -> None:
    # Review 2 of TD-5381: worker and validator showed no mark.
    assert sorted(shared_with(DOCS, "main", "brain")) == ["main.validator", "main.worker"]
    assert sorted(shared_with(DOCS, "main", "worker")) == ["main.brain", "main.validator"]
    assert sorted(shared_with(DOCS, "main", "validator")) == ["main.brain", "main.worker"]


def test_a_shared_list_item_does_not_block_an_unrelated_edit() -> None:
    text = (
        "presets:\n  main:\n    brain:\n      slug: m/x\n      fallbacks:\n        - &fb\n"
        "          slug: f/1\n    worker:\n      slug: m/y\n      fallbacks:\n        - *fb\n"
    )
    assert unshare(text, ("presets", "main", "brain")) == text


def test_an_alias_inside_a_block_scalar_is_text() -> None:
    text = (
        "presets:\n  main:\n    description: |\n      worker: *a means shared\n"
        "    brain: &a\n      slug: m/x\n"
    )
    assert unshare(text, ("presets", "main", "brain")) == text
