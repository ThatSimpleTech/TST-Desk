"""Whether a tier's model takes images when its config does not say (TD-5435).

A tier's ``vision: true`` or ``vision: false`` always wins. A tier that
leaves it out follows its model:

1. What the model's host last said in its model list, kept here per
   ``(base_url, slug)``. Lists are read where they are already fetched:
   the model-card refresh (Settings' Refresh and the background refresh,
   TD-5185 and TD-5197), Add a model's list and the local-server scan
   (TD-5172, TD-5180), and a loopback tier's slug discovery (TD-1805). An
   image refused while the model's host has never been asked starts one
   more such fetch, in the background (``model_cards.check_vision``).
   ``model_setup.parse_model_list`` reads the shapes hosts publish.
2. Otherwise, whether the model's name matches ``vision_models`` in
   config.yaml: a short shipped list of families whose every model reads
   images. A list, not code, because model names are config (§2.7).
3. Otherwise off, as every tier was before TD-5435. The source says
   whether that is because no list has named the model yet
   (``unchecked``) or because one did and said nothing (``none``).

Deciding reads memory only, so a send never waits on the network.

A row that says nothing about images keeps the answer an earlier list
gave: a host that stops publishing the field has not stopped taking
images. Only Settings' Refresh, the person asking again, replaces such an
answer with "not said" (``forget_silent``). A list that names exactly one
model also records it as the model served at that URL, which is how a
loopback tier with no ``slug`` (TD-1805) is judged before its first turn
has discovered the model again.

The answers outlive a restart, like learned token ratios (TD-5013). The
daemon turns persistence on at startup with ``model-vision.json`` in its
data folder; a store built without a path, which is what every test
builds, never touches disk. The file is::

    {"version": 1,
     "models": [{"base_url": "...", "model": "...", "vision": true | false | null}],
     "served": [{"base_url": "...", "model": "..."}]}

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
from typing import Any, NamedTuple

from .config import ModelConfig, TierConfig
from .data_version import read_only
from .logging import get_logger
from .protocol import EndpointModel, VisionSource

log = get_logger("tstd.model_vision")

VISION_FILE = "model-vision.json"
FILE_VERSION = 1

VisionKey = tuple[str, str]
"""``(base_url, model)``: one model behind one endpoint, the model in lower case."""


class ImageSupport(NamedTuple):
    """Whether a tier takes images, and what decided it."""

    on: bool
    source: VisionSource


def base_key(base_url: str) -> str:
    """An endpoint as the store keys it: no surrounding space, no trailing slash."""
    return base_url.strip().rstrip("/")


def vision_key(base_url: str, slug: str) -> VisionKey:
    """The store key: the URL without a trailing slash, the slug in any capitals (TD-5197)."""
    return (base_key(base_url), slug.strip().casefold())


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
        # A model a list named: True or False when it said, None when it did not.
        self._known: dict[VisionKey, bool | None] = {}
        # An endpoint whose last list named exactly one model: that model.
        self._served: dict[str, str] = {}
        self._path: Path | None = None
        self._dirty = False
        self._save_failed = False
        self._save_lock = asyncio.Lock()
        # Moves whenever an answer changes, so a caller can tell whether a
        # listing changed one without diffing the store.
        self.generation = 0

    @property
    def path(self) -> Path | None:
        """The file answers are saved to; ``None`` while memory only."""
        return self._path

    def known(self, base_url: str, slug: str) -> bool | None:
        """The host's last answer for *slug* at *base_url*, or ``None`` if it gave none."""
        return self._known.get(vision_key(base_url, slug))

    def checked(self, base_url: str, slug: str) -> bool:
        """Whether a list from *base_url* has named *slug* at all."""
        return vision_key(base_url, slug) in self._known

    def served_model(self, base_url: str) -> str | None:
        """The one model *base_url*'s last list named, or ``None``."""
        return self._served.get(base_key(base_url))

    def learn(
        self, base_url: str, rows: Iterable[EndpointModel], *, forget_silent: bool = False
    ) -> int:
        """Keep what *base_url*'s model list says; return how many answers changed.

        An empty list (a failed fetch) changes nothing. A row that says
        nothing about images keeps an earlier answer, unless *forget_silent*
        (Settings' Refresh). Memory only: :meth:`save` writes the file.
        """
        listed = list(rows)
        if not listed:
            return 0
        base = base_key(base_url)
        served = listed[0].id if len(listed) == 1 else None
        if served != self._served.get(base):
            if served is None:
                self._served.pop(base, None)
            else:
                self._served[base] = served
            self._dirty = True
        changed = 0
        for row in listed:
            key = vision_key(base, row.id)
            before = self._known.get(key)
            if row.vision is None and key in self._known and not forget_silent:
                continue
            if key not in self._known or before != row.vision:
                self._dirty = True
                if before != row.vision:
                    changed += 1
                self._known[key] = row.vision
        if changed:
            self.generation += 1
            log.info(
                "model image support learned",
                extra={"extra_fields": {"base_url": base, "changed": changed}},
            )
        return changed

    def clear(self) -> None:
        """Forget every answer. Tests call this; the daemon never does."""
        self._known.clear()
        self._served.clear()
        self.generation += 1

    def enable_persistence(self, path: Path) -> None:
        """Load *path*, then save to it as answers change. Never raises.

        What this store already learned in memory is newer than the file's
        and is kept.
        """
        self._path = path
        try:
            known, served = _load(path)
        except Exception as e:
            # The backstop for a bad input ``_load`` does not know of: the
            # daemon calls this on startup, and a cache must never stop it.
            log.warning(
                "model image support file could not be loaded; it is relearned",
                extra={"extra_fields": {"path": str(path), "error": repr(e)}},
            )
            known, served = {}, {}
        for key, value in known.items():
            self._known.setdefault(key, value)
        for base, model in served.items():
            self._served.setdefault(base, model)

    async def save(self) -> None:
        """Write the answers to the file, off the event loop, if any changed since the last save."""
        async with self._save_lock:
            path = self._path
            if path is None or not self._dirty:
                return
            self._dirty = False
            # The snapshot is taken here, on the loop, so no learn can change
            # the mappings while the thread writes them.
            data = {
                "version": FILE_VERSION,
                "models": [
                    {"base_url": base_url, "model": model, "vision": value}
                    for (base_url, model), value in sorted(self._known.items())
                ],
                "served": [
                    {"base_url": base, "model": model}
                    for base, model in sorted(self._served.items())
                ],
            }
            await self._write(path, json.dumps(data, indent=2) + "\n")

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


def _named(entry: Any) -> tuple[str, str] | None:
    """An entry's ``(base_url, model)`` when both are non-empty strings."""
    if not isinstance(entry, dict):
        return None
    base_url, model = entry.get("base_url"), entry.get("model")
    if isinstance(base_url, str) and base_url and isinstance(model, str) and model:
        return base_url, model
    return None


def _load(path: Path) -> tuple[dict[VisionKey, bool | None], dict[str, str]]:
    """The usable entries of *path*. A missing file is silent; a bad one is logged once."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, {}
    except (OSError, UnicodeDecodeError) as e:
        log.warning(
            "model image support file unreadable; it is relearned",
            extra={"extra_fields": {"path": str(path), "error": repr(e)}},
        )
        return {}, {}
    try:
        data: Any = json.loads(text)
    except (ValueError, RecursionError) as e:
        log.warning(
            "model image support file is not valid JSON; it is relearned",
            extra={"extra_fields": {"path": str(path), "error": str(e)}},
        )
        return {}, {}
    version = data.get("version") if isinstance(data, dict) else None
    models = data.get("models") if isinstance(data, dict) else None
    served_rows = data.get("served", []) if isinstance(data, dict) else None
    # bool is an int to ==; ``"version": true`` is not version 1.
    if (
        isinstance(version, bool)
        or version != FILE_VERSION
        or not isinstance(models, list)
        or not isinstance(served_rows, list)
    ):
        log.warning(
            "model image support file has an unknown shape; it is relearned",
            extra={"extra_fields": {"path": str(path)}},
        )
        return {}, {}
    known: dict[VisionKey, bool | None] = {}
    served: dict[str, str] = {}
    skipped = 0
    for entry in models:
        named = _named(entry)
        value = entry.get("vision") if named is not None else None
        if named is None or not (value is None or isinstance(value, bool)):
            skipped += 1
        else:
            known[vision_key(*named)] = value
    for entry in served_rows:
        named = _named(entry)
        if named is None:
            skipped += 1
        else:
            served[base_key(named[0])] = named[1]
    if skipped:
        log.warning(
            "model image support file has malformed entries; they are left out",
            extra={"extra_fields": {"path": str(path), "skipped": skipped}},
        )
    return known, served


_PROCESS_STORE = VisionStore()


def process_vision_store() -> VisionStore:
    """The daemon-wide store every caller shares."""
    return _PROCESS_STORE


def enable_vision_persistence(data_dir: str | Path) -> VisionStore:
    """Persist the daemon-wide store in *data_dir* and load it. The daemon's startup hook."""
    store = process_vision_store()
    store.enable_persistence(Path(data_dir) / VISION_FILE)
    return store


def judged_slug(tier: TierConfig, store: VisionStore | None = None) -> str | None:
    """The model *tier* is judged by: its slug, or the one its loopback server last served.

    A tier with no ``slug`` (TD-1805) learns its model on its first turn of
    each daemon run; until then the model the store saw served at that URL
    stands in for it.
    """
    if tier.slug is not None:
        return tier.slug
    return (store or process_vision_store()).served_model(tier.base_url)


def image_support(
    config: ModelConfig, tier: TierConfig, store: VisionStore | None = None
) -> ImageSupport:
    """Whether *tier* takes images, and why. Reads memory only; never a request.

    *tier* is the effective tier the call goes to, credential host applied,
    so its ``base_url`` is the host whose list was read.
    """
    if tier.vision is not None:
        return ImageSupport(tier.vision, "config")
    store = store or process_vision_store()
    slug = judged_slug(tier, store)
    if slug is None:
        # No slug and no list from its server yet: nothing to judge by.
        return ImageSupport(False, "unchecked")
    learned = store.known(tier.base_url, slug)
    if learned is not None:
        return ImageSupport(learned, "host")
    if name_takes_images(slug, config.vision_models):
        return ImageSupport(True, "name")
    if store.checked(tier.base_url, slug):
        return ImageSupport(False, "none")
    return ImageSupport(False, "unchecked")


def takes_images(config: ModelConfig, tier: TierConfig, store: VisionStore | None = None) -> bool:
    """Whether *tier* takes images: config, else its host's word, else its name."""
    return image_support(config, tier, store).on
