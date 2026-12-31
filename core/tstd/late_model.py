"""Message models whose reader is built when the first message of its kind comes.

The engine knows some 230 kinds of message, and a day's work uses a part of
them. Pydantic builds a reader and a writer for each class while the class is
defined, a third of a second and several megabytes for all of them. A model
that inherits from this module's :class:`BaseModel` builds its own at its first
use and is the same model in every other way (TD-5572).
"""

from __future__ import annotations

import threading
from typing import Any

import pydantic

#: Pydantic builds a late model without a lock of its own, and two threads may
#: meet a model's first use at the same moment. Reentrant: building a model can
#: ask for another one.
_building = threading.RLock()


class BaseModel(pydantic.BaseModel):
    """A pydantic model that is built at its first use."""

    model_config = pydantic.ConfigDict(defer_build=True)

    @classmethod
    def model_rebuild(
        cls,
        *,
        force: bool = False,
        raise_errors: bool = True,
        _parent_namespace_depth: int = 0,
        _types_namespace: Any = None,
    ) -> bool | None:
        """Build this model once, whoever asks first.

        The names in its annotations are looked up in its module, as at the
        definition of the class, and never among the local names of whoever
        happened to use it first (the depth pydantic passes is for those).
        """
        with _building:
            return super().model_rebuild(
                force=force,
                raise_errors=raise_errors,
                _parent_namespace_depth=0,
                _types_namespace=_types_namespace,
            )
