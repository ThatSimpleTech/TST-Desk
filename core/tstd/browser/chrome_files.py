"""The files of a folder, answered to the page by the driver itself (TD-5591).

A page opened as ``file://`` can't load modules, and a server would need a
port. So the page gets an address of its own, ``http://<name>.tst-desk.localhost/``,
and the driver answers each request to it from one folder. Nothing outside
that folder is handed out, links that lead out of it included.

Inside it nothing is held back: the page's scripts can read every file of the
folder, ``.env`` and ``.git`` too, and send what they read to any address, as
they could on a server that serves the folder. Chrome's own ``file://`` allows
neither. Which folder a page gets is the caller's decision.
"""

from __future__ import annotations

import base64
import codecs
import http
import mimetypes
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import quote, unquote, urlsplit

from .chrome_pipe import PIECE_BYTES

#: What the made-up addresses end in. No name below it is ever looked up (a flag
#: in ``chrome_start``): a request the driver isn't asked about goes nowhere,
#: and a server of the person's own at ``http://shop.localhost/`` is still found.
SITES = "tst-desk.localhost"
#: Chrome closes the pipe at a message over 100 MB, and base64 makes 4 bytes of 3.
WHOLE_FILE_BYTES = 70 * 1024 * 1024
#: One part of a film or a sound. Chrome asks for the next one by itself.
PART_BYTES = 4 * 1024 * 1024

#: The web's own kinds, fixed here: on Windows the registry decides otherwise,
#: and a module that isn't JavaScript by its header doesn't run.
WEB_TYPES: dict[str, str] = {
    ".html": "text/html",
    ".htm": "text/html",
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".map": "application/json",
    ".webmanifest": "application/manifest+json",
    ".wasm": "application/wasm",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".glb": "model/gltf-binary",
    ".gltf": "model/gltf+json",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".txt": "text/plain",
    ".md": "text/plain",
    ".xml": "text/xml",
}
_OTHER_TYPES = mimetypes.MimeTypes()  # the list Python carries, not the computer's
_RANGE = re.compile(r"bytes=(\d*)-(\d*)")


@dataclass
class Answer:
    """What the page gets for one request."""

    code: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    #: Instead of ``body`` for a long file: it is open, and read and closed while it is sent.
    file: BinaryIO | None = None
    #: Why there is no file, for the agent; the page only sees the code.
    why: str = ""

    def params(self, request_id: str) -> dict[str, Any]:
        """As ``Fetch.fulfillRequest`` wants it, without the content of ``file``."""
        headers = [{"name": name, "value": value} for name, value in self.headers.items()]
        return {
            "requestId": request_id,
            "responseCode": self.code,
            # Without a phrase Chrome's message about a missing file has none either.
            "responsePhrase": http.HTTPStatus(self.code).phrase,
            "responseHeaders": headers,
            "body": base64.b64encode(self.body).decode("ascii"),
        }


def host_name(folder: str) -> str:
    """A name for *folder* that can stand before ``.tst-desk.localhost``."""
    name = re.sub(r"[^a-z0-9]+", "-", os.path.basename(folder.rstrip("/\\")).lower())
    return name.strip("-")[:40].strip("-") or "page"


def content_type(path: str, file: BinaryIO | None = None) -> str:
    """The kind of the file, with its letters' coding when the whole *file* is plainly UTF-8."""
    ending = os.path.splitext(path)[1].lower()
    kind = WEB_TYPES.get(ending) or _OTHER_TYPES.guess_type(path)[0]
    kind = kind or "application/octet-stream"
    if file is not None and (kind.startswith("text/") or kind == "image/svg+xml"):
        letters = codecs.getincrementaldecoder("utf-8")()
        try:
            while piece := file.read(PIECE_BYTES):
                letters.decode(piece)
            letters.decode(b"", final=True)
        except UnicodeDecodeError:
            return kind  # the page itself says which coding, or Chrome guesses
        return f"{kind}; charset=utf-8"
    return kind


@dataclass(frozen=True)
class LocalSite:
    """One folder under one address."""

    host: str
    folder: str

    @property
    def origin(self) -> str:
        return f"http://{self.host}"

    def address_of(self, path: str) -> str | None:
        """The address of the file or folder *path*, or None when it lies outside."""
        real = os.path.realpath(path)
        if not self._inside(real):
            return None
        rest = os.path.relpath(real, self.folder).replace(os.sep, "/")
        if rest == ".":
            return f"{self.origin}/"
        return f"{self.origin}/{quote(rest)}{'/' if os.path.isdir(real) else ''}"

    def path_of(self, address: str) -> str | None:
        """The file behind *address*, which may not exist; None for another site's."""
        parts = urlsplit(address)
        if parts.scheme != "http" or parts.netloc != self.host:
            return None
        return os.path.join(self.folder, *(p for p in unquote(parts.path).split("/") if p))

    def short(self, address: str) -> str:
        """*address* without the made-up host, as the agent knows its files."""
        return address.removeprefix(f"{self.origin}/") if address != f"{self.origin}/" else "/"

    def _inside(self, real: str) -> bool:
        root = self.folder.rstrip(os.sep) + os.sep
        return real == self.folder or real.startswith(root)

    def answer(self, method: str, address: str, headers: Mapping[str, str]) -> Answer:
        """The file for one request. Blocking: call it off the loop."""
        if method not in ("GET", "HEAD"):
            return Answer(405, why=f"nothing here takes a {method}: the page has no server")
        asked = unquote(urlsplit(address).path)
        if "\0" in asked or "\\" in asked:
            return Answer(404, why="not a file's name")
        path = os.path.join(self.folder, *(p for p in asked.split("/") if p))
        real = os.path.realpath(path)
        if not self._inside(real):
            return Answer(404, why=f"it leads out of the folder {self.folder}")
        if os.path.isdir(real):
            if not asked.endswith("/"):
                return Answer(301, {"Location": f"{quote(asked)}/"})
            real = os.path.realpath(os.path.join(real, "index.html"))
            if not self._inside(real):
                return Answer(404, why=f"it leads out of the folder {self.folder}")
        try:
            return self._file(real, {k.lower(): v for k, v in headers.items()}, method)
        except (FileNotFoundError, NotADirectoryError):
            return Answer(404, why="there is no such file")
        except OSError as exc:
            return Answer(403, why=f"the file can't be read: {exc.strerror or exc}")

    def _file(self, real: str, headers: Mapping[str, str], method: str) -> Answer:
        if not stat.S_ISREG(os.stat(real).st_mode):
            # A pipe between programs, for instance: reading one may never end.
            return Answer(403, why="it is no ordinary file")
        file = open(real, "rb", opener=_at_once)  # noqa: SIM115 - a long one is closed when sent
        long = False
        try:
            size = os.fstat(file.fileno()).st_size
            # The agent has just changed the file: never an old copy of it.
            told = {"Cache-Control": "no-store", "Accept-Ranges": "bytes"}
            part = _RANGE.fullmatch(headers.get("range", "").replace(" ", ""))
            if part is None or part.groups() == ("", ""):
                if size > WHOLE_FILE_BYTES:
                    why = f"{size / 1e6:.0f} MB is too much to hand over without a server"
                    return Answer(413, why=why)
                told["Content-Type"] = content_type(real, file)
                file.seek(0)
                if method == "HEAD":
                    return Answer(200, told)
                if size > PIECE_BYTES:
                    long = True
                    return Answer(200, told, file=file)
                return Answer(200, told, file.read())
            first, last = _part(part.group(1), part.group(2), size)
            if first > last:
                return Answer(416, {"Content-Range": f"bytes */{size}"})
            file.seek(first)
            body = file.read(last - first + 1)
        finally:
            if not long:
                file.close()
        told["Content-Type"] = content_type(real)
        told["Content-Range"] = f"bytes {first}-{first + len(body) - 1}/{size}"
        return Answer(206, told, b"" if method == "HEAD" else body)


def _at_once(path: str, flags: int) -> int:
    """Open without waiting for another program, should it be a pipe by now."""
    return os.open(path, flags | getattr(os, "O_NONBLOCK", 0))


def _part(first: str, last: str, size: int) -> tuple[int, int]:
    if not first:  # the last so many bytes
        start, end = max(0, size - int(last)), size - 1
    else:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
    return start, min(end, start + PART_BYTES - 1)


def index_missing(folder: str) -> str:
    """What to say when *folder* has no ``index.html``: the pages it does have. Blocking."""
    try:
        pages = sorted(p.name for p in Path(folder).iterdir() if p.suffix in (".html", ".htm"))
    except OSError:
        pages = []
    has = f" It has {', '.join(pages[:10])}." if pages else " It has no page at all."
    return f"There is no index.html in {folder}.{has}"
