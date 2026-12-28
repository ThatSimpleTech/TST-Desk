"""Large libraries the engine needs only for some of its work (TD-5572).

``from .late import httpx`` gives a stand-in that imports the library when
something in it is first asked for: a request to a model server, a search in
files, a pairing code. An engine that only shows its chats never loads them.

Code that needs a library while its own module loads (a class that inherits
from one of its classes) has to import it the ordinary way.

``from .late import late_re as re`` is ``re`` itself, only that a pattern is
compiled when it is first used. For modules whose patterns take long to
compile and are seldom needed: how a provider says that an account is empty.
"""

from __future__ import annotations

import importlib
import re
import types
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    # Read by the type checker, and by PyInstaller to know what to pack.
    import html as html
    import smtplib as smtplib

    import httpx as httpx
    import httpx_sse as httpx_sse
    import jsonschema as jsonschema
    import regex as regex
    import segno as segno

    late_re = re
else:

    class _Late(types.ModuleType):
        """Stands in for a module until it is used, and passes everything on to it."""

        def _real(self) -> types.ModuleType:
            known = self.__dict__
            if "_module" not in known:
                known["_module"] = importlib.import_module(self.__name__)
            return known["_module"]

        def __getattr__(self, name: str) -> Any:
            return getattr(self._real(), name)

        def __setattr__(self, name: str, value: Any) -> None:
            setattr(self._real(), name, value)

        def __delattr__(self, name: str) -> None:
            delattr(self._real(), name)

    class _LatePattern:
        """A pattern that is compiled when something of it is first asked for."""

        def __init__(self, pattern: str | bytes, flags: int = 0) -> None:
            self._made_of = (pattern, flags)

        def __getattr__(self, name: str) -> Any:
            if "_compiled" not in self.__dict__:
                self._compiled = re.compile(*self._made_of)
            value = getattr(self._compiled, name)
            self.__dict__[name] = value  # asked for once: the next time it is there
            return value

    class _LateRe(types.ModuleType):
        compile = _LatePattern

        def __getattr__(self, name: str) -> Any:
            return getattr(re, name)

    late_re = _LateRe("re")
    html = _Late("html")
    httpx = _Late("httpx")
    httpx_sse = _Late("httpx_sse")
    jsonschema = _Late("jsonschema")
    regex = _Late("regex")
    segno = _Late("segno")
    smtplib = _Late("smtplib")


def late_function(module: str, name: str) -> Callable[..., Any]:
    """The function *name* of *module*, which is imported at the first call.

    Import the function itself under ``TYPE_CHECKING`` beside it: the type
    checker reads that line, and PyInstaller packs what it names.
    """

    def call(*args: Any, **kwargs: Any) -> Any:
        return getattr(importlib.import_module(module), name)(*args, **kwargs)

    call.__name__ = call.__qualname__ = name
    return call
