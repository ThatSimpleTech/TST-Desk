"""The files of a folder, answered to the page by the driver itself (TD-5591).

A page opened as ``file://`` can't load modules, and a server would need a
port. So the page gets an address of its own, ``http://<name>.tst-desk.localhost/``,
and the driver answers each request to it from one folder. Nothing outside
that folder is handed out, links that lead out of it included.

Nor is anything below it whose name begins with a dot, or that lies in such a
folder: ``.env``, ``.git``. The page's scripts can read all the rest, and send
it to any address, as they could on a server that serves the folder; Chrome's
own ``file://`` allows neither. Which folder a page gets is the caller's
decision. A page the agent itself named in a hidden folder opens all the same,
with what lies beside and below it (:func:`named_in`).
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
#: Letters nobody sees. Some disks pass over them in a name (HFS+ of older Macs),
#: so that a name with one of them before the dot opens the hidden file.
_UNSEEN = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U000e0000-\U000e0fff]+"
)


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
    #: The hidden file or folder that was asked for, as the agent is told it.
    hidden: str = ""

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


def is_hidden(name: str) -> bool:
    """Whether the name of a file or folder begins with a dot."""
    return name not in (".", "..") and _UNSEEN.sub("", name).startswith(".")


def named_in(folder: str, real: str) -> tuple[str, ...]:
    """The hidden things of *folder* that a page has because the agent named *real* there.

    That is the folder it lies in, when that one is hidden or lies in a hidden
    one, and the page itself, when its own name begins with a dot. Blocking.
    """
    own = real if os.path.isdir(real) else os.path.dirname(real)
    named: tuple[str, ...] = ()
    for path in (own, real):
        if LocalSite("", folder, named).hides(path):
            named = (*named, path)
    return named


def leads_to_hidden(asked: str, real: str, folder: str = "") -> bool:
    """Whether *real*, where *asked* leads, is hidden and *asked* doesn't say so. Blocking.

    It has a link with an ordinary name then. What is above *folder* doesn't
    count, nor, without one, what the link and its target have in common.
    """
    if not folder:
        try:
            beside = os.path.realpath(os.path.dirname(asked.rstrip(os.sep)))
            folder = os.path.commonpath([beside, real])
        except ValueError:  # another drive of Windows
            folder = Path(real).anchor
    said = Path(asked).parts
    names = (_below(folder, real) or "").split(os.sep)
    return any(is_hidden(name) and name not in said for name in names)


@dataclass(frozen=True)
class LocalSite:
    """One folder under one address."""

    host: str
    folder: str
    #: What :func:`named_in` gave for the page it was made for. Pages with
    #: something of that kind have an address of their own, which keeps it from
    #: the scripts of the other pages of the folder.
    named: tuple[str, ...] = ()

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
        return _below(self.folder, real) is not None

    def hides(self, path: str) -> bool:
        """Whether *path*, a full one, is a hidden thing of this folder that nobody named."""
        ways = [_below(root, path) for root in (self.folder, *self.named)]
        rest = [way for way in ways if way is not None]
        return bool(rest) and all(any(map(is_hidden, way.split(os.sep))) for way in rest)

    def answer(
        self, method: str, address: str, headers: Mapping[str, str], page: LocalSite | None = None
    ) -> Answer:
        """The file for one request. Blocking: call it off the loop.

        *page* is the site of the page that asks, where that is another one: what
        is hidden from it there isn't handed to it by this address either.
        """
        if method not in ("GET", "HEAD"):
            return Answer(405, why=f"nothing here takes a {method}: the page has no server")
        asked = unquote(urlsplit(address).path)
        names = [name for name in re.split(r"[/\\]", asked) if name]
        path = os.path.join(self.folder, *names)
        if self.hides(path):
            # Without a look at the disk: the page can't even learn whether it is there.
            return Answer(404, hidden="/".join(names))
        if "\0" in asked or "\\" in asked:
            return Answer(404, why="not a file's name")
        real = os.path.realpath(path)
        if refused := self._kept_back(names, real, page):
            return refused
        if os.path.isdir(real):
            if not asked.endswith("/"):
                return Answer(301, {"Location": f"{quote(asked)}/"})
            real = os.path.realpath(os.path.join(real, "index.html"))
            if refused := self._kept_back([*names, "index.html"], real, page):
                return refused
        try:
            return self._file(real, {k.lower(): v for k, v in headers.items()}, method)
        except (FileNotFoundError, NotADirectoryError):
            return Answer(404, why="there is no such file")
        except OSError as exc:
            return Answer(403, why=f"the file can't be read: {exc.strerror or exc}")

    def _kept_back(self, names: list[str], real: str, page: LocalSite | None) -> Answer | None:
        """The refusal when what the *names* lead to, *real*, isn't for the page, or None."""
        if not self._inside(real):
            return Answer(404, why=f"it leads out of the folder {self.folder}")
        for site in (self, page):
            if site is not None and site.hides(real):
                rest = (_below(site.folder, real) or "").replace(os.sep, "/")
                return Answer(404, hidden=f"{'/'.join(names)} (which is {rest})")
        return None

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


def _below(root: str, path: str) -> str | None:
    """What *path* has after the folder *root*, "" for the folder itself; None outside it."""
    if path == root:
        return ""
    begin = root.rstrip(os.sep) + os.sep
    return path[len(begin) :] if path.startswith(begin) else None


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
