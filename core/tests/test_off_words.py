"""A setting whose choice is the word ``off`` takes it as the guide writes it (TD-5537)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal, get_args, get_origin

import pytest
from pydantic import BaseModel

from tstd.config import ConfigError, ModelConfig, default_config_yaml, load_config


def _config(tmp_path: Path, written: str) -> Path:
    shipped = default_config_yaml()
    line = "  enforcement: enforce"
    assert shipped.count(line) == 1
    path = tmp_path / "config.yaml"
    path.write_text(shipped.replace(line, f"  enforcement: {written}", 1), encoding="utf-8")
    return path


# PyYAML reads an unquoted off, no or false as the boolean false.
@pytest.mark.parametrize("written", ["off", "'off'", "Off", "no", "false"])
def test_the_loop_is_switched_off_the_way_the_guide_says(tmp_path: Path, written: str) -> None:
    assert load_config(_config(tmp_path, written)).loop.enforcement == "off"


@pytest.mark.parametrize("written", ["on", "true"])
def test_a_bare_on_names_no_mode_and_says_what_to_write(tmp_path: Path, written: str) -> None:
    with pytest.raises(ConfigError, match=r"loop\.enforcement: .*write enforce, remind or"):
        load_config(_config(tmp_path, written))


def _parts(annotation: Any) -> Iterator[Any]:
    """The annotation itself and everything inside its unions and containers."""
    yield annotation
    if get_origin(annotation) is not Literal:
        for part in get_args(annotation):
            yield from _parts(part)


def _word_settings(
    model: type[BaseModel], seen: set[type[BaseModel]]
) -> Iterator[tuple[type[BaseModel], str, tuple[Any, ...]]]:
    """Every field under *model* that offers ``off`` or ``on`` as a word."""
    if model in seen:
        return
    seen.add(model)
    for name, field in model.model_fields.items():
        for part in _parts(field.annotation):
            if get_origin(part) is Literal and {"off", "on"} & set(get_args(part)):
                yield model, name, get_args(part)
            elif isinstance(part, type) and issubclass(part, BaseModel):
                yield from _word_settings(part, seen)


def test_every_setting_that_offers_off_or_on_takes_the_bare_word() -> None:
    found = list(_word_settings(ModelConfig, set()))
    names = {f"{model.__name__}.{name}" for model, name, _ in found}
    # The walk reaches nested sections, or it would pass by finding nothing.
    assert {"LoopConfig.enforcement", "SandboxDefaults.default", "AutonomyConfig.verify"} <= names
    for model, name, choices in found:
        for word, value in (("off", False), ("on", True)):
            if word in choices:
                assert getattr(model.model_validate({name: value}), name) == word, f"{name}: {word}"
