"""Whether a tier's model takes images when its config does not say (TD-5435).

A tier's ``vision: true`` or ``vision: false`` always wins. A tier that
leaves it out follows its model:

1. What the model's host last said in its model list, kept here per
   ``(base_url, slug)``. Lists are read only where they are already
   fetched: the model-card refresh (Settings' Refresh and the background
   refresh, TD-5185 and TD-5197), Add a model's list and the local-server
   scan (TD-5172, TD-5180), and a loopback tier's slug discovery (TD-1805).
   ``model_setup.parse_model_list`` reads the shapes hosts publish.
2. Otherwise, whether the model's name matches ``vision_models`` in
   config.yaml: a short shipped list of families whose every model reads
   images. A list, not code, because model names are config (§2.7).
3. Otherwise off, as every tier was before TD-5435.

Nothing here makes a request, so a send never waits on the network: a
model no list has named yet is decided by its name, and a host that later
says otherwise replaces the answer at its next listing.

The answers outlive a restart, like learned token ratios (TD-5013). The
daemon turns persistence on at startup with ``model-vision.json`` in its
data folder; a store built without a path, which is what every test
builds, never touches disk. The file is::

    {"version": 1, "models": [{"base_url": "...", "model": "...", "vision": true}]}

It is a cache: a missing file is the first run, and an unreadable one is
logged once and relearned at the next listing. ``learn`` changes memory
only; each place that learns then awaits ``save``, which rewrites the whole
file off the event loop through a temp file and ``os.replace``. Saves run
one at a time, each writing what memory holds when it starts, so an older
answer never lands after a newer one. A failing save is logged once per
store and never reaches the caller.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import tempfile
from collections.abc import Iterable, Sequence
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Literal, NamedTuple

from .config import ModelConfig, TierConfig
from .data_version import read_only
from .logging import get_logger
from .protocol import EndpointModel

log = get_logger("tstd.model_vision")

VISION_FILE = "model-vision.json"
FILE_VERSION = 1

VisionKey = tuple[str, str]
"""``(base_url, model)``: one model behind one endpoint, the model in lower case."""

VisionSource = Literal["config", "host", "name", "none"]


class ImageSupport(NamedTuple):
    """Whether a tier takes images, and what decided it."""

    on: bool
    source: VisionSource


def vision_key(base_url: str, slug: str) -> VisionKey:
    """The store key: the URL without a trailing slash, the slug in any capitals (TD-5197)."""
    return (base_url.strip().rstrip("/"), slug.strip().casefold())


def name_takes_images(slug: str, patterns: Sequence[str]) -> bool:
    """Whether *slug*'s model name matches one of *patterns* (``vision_models``).

    The name is the part after the last ``/`` (``openai/gpt-4o`` is
    ``gpt-4o``), compared without regard to case.
    """
    name = slug.strip().casefold().rsplit("/", 1)[-1]
    return any(fnmatchcase(name, pattern.strip().casefold()) for pattern in patterns)


class VisionStore:
    """What hosts said about image input, per model. Memory only until a path is set."""

    def __init__(self) -> None:
        self._known: dict[VisionKey, bool] = {}
        self._path: Path | None = None
        self._dirty = False
        self._save_failed = False
        self._save_lock = asyncio.Lock()
        # Moves on every change, so a caller can tell whether a listing
        # changed any answer without diffing the store.
        self.generation = 0

    @property
    def path(self) -> Path | None:
        """The file answers are saved to; ``None`` while memory only."""
        return self._path

    def known(self, base_url: str, slug: str) -> bool | None:
        """The host's last answer for *slug* at *base_url*, or ``None`` if it gave none."""
        return self._known.get(vision_key(base_url, slug))

    def learn(self, base_url: str, rows: Iterable[EndpointModel]) -> int:
        """Keep what each row of *base_url*'s model list says; return how many answers changed.

        A row that says nothing about images leaves an earlier answer alone.
        Memory only: :meth:`save` writes the file.
        """
        changed = 0
        for row in rows:
            if row.vision is None:
                continue
            key = vision_key(base_url, row.id)
            if self._known.get(key) != row.vision:
                self._known[key] = row.vision
                changed += 1
        if changed:
            self.generation += 1
            self._dirty = True
            log.info(
                "model image support learned",
                extra={"extra_fields": {"base_url": base_url, "changed": changed}},
            )
        return changed

    def clear(self) -> None:
        """Forget every answer. Tests call this; the daemon never does."""
        self._known.clear()
        self.generation += 1

    def enable_persistence(self, path: Path) -> None:
        """Load *path*, then save to it as answers change. Never raises.

        An answer this store already learned in memory is newer than the
        file's and is kept.
        """
        self._path = path
        try:
            loaded = _load(path)
        except Exception as e:
            # The backstop for a bad input ``_load`` does not know of: the
            # daemon calls this on startup, and a cache must never stop it.
            log.warning(
                "model image support file could not be loaded; it is relearned",
                extra={"extra_fields": {"path": str(path), "error": repr(e)}},
            )
            loaded = {}
        for key, value in loaded.items():
            self._known.setdefault(key, value)

    async def save(self) -> None:
        """Write the answers to the file, off the event loop, if any changed since the last save."""
        async with self._save_lock:
            path = self._path
            if path is None or not self._dirty:
                return
            self._dirty = False
            # The snapshot is taken here, on the loop, so no learn can change
            # the mapping while the thread writes it.
            entries = [
                {"base_url": base_url, "model": model, "vision": value}
                for (base_url, model), value in sorted(self._known.items())
            ]
            text = json.dumps({"version": FILE_VERSION, "models": entries}, indent=2) + "\n"
            await self._write(path, text)

    async def _write(self, path: Path, text: str) -> None:
        try:
            await asyncio.to_thread(_atomic_write, path, text)
        except Exception as e:
            # A cache that cannot be written must not fail a refresh or a
            # turn. One line per store, not one per listing.
            if not self._save_failed:
                self._save_failed = True
                log.warning(
                    "model image support not saved; it stays in memory, "
                    "and later save failures are not logged",
                    extra={"extra_fields": {"path": str(path), "error": repr(e)}},
                )


def _atomic_write(path: Path, text: str) -> None:
    """Same-folder temp file plus ``os.replace``; the temp never outlives a failure."""
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _load(path: Path) -> dict[VisionKey, bool]:
    """The usable entries of *path*. A missing file is silent; a bad one is logged once."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as e:
        log.warning(
            "model image support file unreadable; it is relearned",
            extra={"extra_fields": {"path": str(path), "error": repr(e)}},
        )
        return {}
    try:
        data: Any = json.loads(text)
    except (ValueError, RecursionError) as e:
        log.warning(
            "model image support file is not valid JSON; it is relearned",
            extra={"extra_fields": {"path": str(path), "error": str(e)}},
        )
        return {}
    version = data.get("version") if isinstance(data, dict) else None
    models = data.get("models") if isinstance(data, dict) else None
    # bool is an int to ==; ``"version": true`` is not version 1.
    if isinstance(version, bool) or version != FILE_VERSION or not isinstance(models, list):
        log.warning(
            "model image support file has an unknown shape; it is relearned",
            extra={"extra_fields": {"path": str(path)}},
        )
        return {}
    loaded: dict[VisionKey, bool] = {}
    skipped = 0
    for entry in models:
        if not isinstance(entry, dict):
            skipped += 1
            continue
        base_url, model, value = entry.get("base_url"), entry.get("model"), entry.get("vision")
        named = isinstance(base_url, str) and base_url and isinstance(model, str) and model
        if named and isinstance(value, bool):
            loaded[vision_key(str(base_url), str(model))] = value
        else:
            skipped += 1
    if skipped:
        log.warning(
            "model image support file has malformed entries; they are left out",
            extra={"extra_fields": {"path": str(path), "skipped": skipped}},
        )
    return loaded


_PROCESS_STORE = VisionStore()


def process_vision_store() -> VisionStore:
    """The daemon-wide store every caller shares."""
    return _PROCESS_STORE


def enable_vision_persistence(data_dir: str | Path) -> VisionStore:
    """Persist the daemon-wide store in *data_dir* and load it. The daemon's startup hook."""
    store = process_vision_store()
    store.enable_persistence(Path(data_dir) / VISION_FILE)
    return store


def image_support(
    config: ModelConfig, tier: TierConfig, store: VisionStore | None = None
) -> ImageSupport:
    """Whether *tier* takes images, and why. Reads memory only; never a request.

    *tier* is the effective tier the call goes to, credential host applied,
    so its ``base_url`` is the host whose list was read.
    """
    if tier.vision is not None:
        return ImageSupport(tier.vision, "config")
    if tier.slug is None:
        # A loopback model not yet discovered (TD-1805) has no name to judge.
        return ImageSupport(False, "none")
    learned = (store or process_vision_store()).known(tier.base_url, tier.slug)
    if learned is not None:
        return ImageSupport(learned, "host")
    if name_takes_images(tier.slug, config.vision_models):
        return ImageSupport(True, "name")
    return ImageSupport(False, "none")


def takes_images(config: ModelConfig, tier: TierConfig, store: VisionStore | None = None) -> bool:
    """Whether *tier* takes images: config, else its host's word, else its name."""
    return image_support(config, tier, store).on
