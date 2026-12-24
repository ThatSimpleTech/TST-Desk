"""Hold-to-talk: one on/off, and which server hears it (TD-5538).

``speech.enabled`` in config.yaml is the only on/off. The window's microphone
and the transcription both read it, so the Settings switch writes it too. Until
TD-5538 the switch kept ``voice.yaml`` instead, which the microphone never read.

The server is ``speech.base_url``, or ``voice.base_url`` when that is empty:
either block may already hold one.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from .config_editor import apply_edit
from .config_editor_checks import ConfigEditRefused
from .data_version import read_only
from .logging import get_logger
from .voice import load_voice, save_voice, voice_has_endpoint

if TYPE_CHECKING:
    from .config import ModelConfig

log = get_logger(__name__)


def has_server(config: ModelConfig) -> bool:
    return bool(config.speech.base_url) or voice_has_endpoint(config.voice)


def heard_by_voice_block(config: ModelConfig) -> bool:
    """Whether a recording goes to ``voice.base_url``, ``speech`` naming none."""
    return config.speech.enabled and not config.speech.base_url and voice_has_endpoint(config.voice)


def write_switch(config_path: Path, enabled: bool) -> None:
    """Set ``speech.enabled``; :class:`ConfigEditRefused` leaves the file as it was."""
    try:
        apply_edit(config_path, "set", ["speech", "enabled"], enabled)
    except yaml.YAMLError as e:
        raise ConfigEditRefused(
            "write_failed", "config.yaml could not be read. Fix it by hand, then try again."
        ) from e


def carry_over_old_switch(data_dir: Path, config_path: Path) -> None:
    """Move an On from ``voice.yaml`` into config.yaml, once, before it is read."""
    if read_only() is not None or not load_voice(data_dir):
        return
    try:
        write_switch(config_path, True)
    except ConfigEditRefused as e:
        # A config.yaml that does not load: the next start tries again.
        log.warning("dictation switch not carried over", extra={"extra_fields": {"code": e.code}})
        return
    save_voice(data_dir, False)
