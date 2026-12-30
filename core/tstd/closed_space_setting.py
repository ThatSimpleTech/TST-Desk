"""The switch "Run commands in a closed-off space" and its list of websites (TD-5592).

It is off for everybody until the person turns it on. That writes three keys of ``sandbox:`` in
config.yaml, and the list beside them. Linux only: the walls are bubblewrap's.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from .config_editor import apply_edit
from .config_editor_checks import ConfigEditRefused
from .sandbox import BackendStatus, Enforcement

if TYPE_CHECKING:
    from .config import ModelConfig

#: What the list starts with: the public package registries and GitHub's downloads.
WEBSITES = (
    "registry.npmjs.org",
    "registry.yarnpkg.com",
    "pypi.org",
    "files.pythonhosted.org",
    "index.crates.io",
    "static.crates.io",
    "proxy.golang.org",
    "sum.golang.org",
    "rubygems.org",
    "index.rubygems.org",
    "github.com",
    "codeload.github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
)
#: The keys that turning it on writes, the one that does it last.
_KEYS: tuple[tuple[str, str | bool], ...] = (
    ("network", "allowlist"),
    ("auto_allow", True),
    ("default", "on"),
)
#: What the reasons advise a person who has it on already.
_ADVICE = re.compile(r"[,;]? (?:or )?turn (?:it|the closed-off space) off.*")


def is_on(config: ModelConfig) -> bool:
    return config.sandbox.default != "off"


def websites(config: ModelConfig) -> list[str]:
    """The list as Settings shows it: before the first time, what it will be. Who turned the
    sandbox on by hand has no list until there is one, and is shown none."""
    listed = config.closed_space.websites
    if listed is None:
        return [] if is_on(config) else list(WEBSITES)
    return list(listed)


def why_not(status: BackendStatus) -> str:
    """Why it can't be turned on here, as a sentence; empty when it can."""
    if not sys.platform.startswith("linux"):
        return "This works on Linux only so far."
    if status.enforcement is Enforcement.FULL:
        return ""
    if status.unavailable is not None:
        return f"Not possible on this computer: {_ADVICE.sub('', status.unavailable)}."
    gaps = "; ".join(why for _, why in status.gaps)
    return f"Not possible on this computer: its walls would have gaps ({gaps})."


def write_setting(
    config_path: Path, config: ModelConfig, on: bool | None, listed: list[str] | None
) -> None:
    """Turn it on or off, write the list, or both; None leaves that as it is.

    Raises:
        ConfigEditRefused: One of the lines could not be written. Those before it are, and
            the space isn't on unless all of them are.
    """
    if listed is None and on and config.closed_space.websites is None:
        listed = list(WEBSITES)
    try:
        if listed is not None:
            apply_edit(config_path, "set", ["closed_space", "websites"], listed)
        if on is False:
            apply_edit(config_path, "set", ["sandbox", "default"], "off")
        for key, value in _KEYS if on else ():
            if key != "default" or not is_on(config):  # "require" is on, and more
                apply_edit(config_path, "set", ["sandbox", key], value)
    except yaml.YAMLError as e:
        raise ConfigEditRefused(
            "write_failed", "config.yaml could not be read. Fix it by hand, then try again."
        ) from e


__all__ = ["WEBSITES", "is_on", "websites", "why_not", "write_setting"]
