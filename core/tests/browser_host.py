"""A scripted stand-in for the window host's browser socket (TD-5471).

It serves the real line protocol on a real Unix socket, records every
request, and answers from a script, so the driver is tested against the
wire format rather than against itself.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from tstd.browser import TINY_PNG_B64

#: A handler's answer that makes the host read on and never reply.
HANG = object()
#: A handler's answer that makes the host close the connection unanswered.
DROP = object()
#: Raw bytes the host sends instead of JSON.
GARBAGE = b"this is not json\n"

Handler = Callable[[dict[str, Any]], object]


class FakeHost:
    """Answers each request with ``handler(request)``; keeps every request."""

    def __init__(self, path: Path, handler: Handler) -> None:
        self.path = path
        self.handler = handler
        self.requests: list[dict[str, Any]] = []
        self._server: asyncio.AbstractServer | None = None

    def ops(self) -> list[str]:
        return [str(r.get("op")) for r in self.requests]

    async def start(self) -> None:
        self._server = await asyncio.start_unix_server(self._serve, path=str(self.path))

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while line := await reader.readline():
                request = json.loads(line)
                self.requests.append(request)
                answer = self.handler(request)
                if answer is HANG:
                    # Wait for the client to give up and close its end.
                    await reader.read()
                    return
                if answer is DROP:
                    return
                data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
                writer.write(data if data.endswith(b"\n") else data + b"\n")
                await writer.drain()
        except (ConnectionError, OSError):
            return
        finally:
            writer.close()


def short_socket_path(tmp_path: Path) -> tuple[Path, Path | None]:
    """A socket path under the 104-byte macOS limit, and a dir to remove after."""
    path = tmp_path / "browser.sock"
    if len(str(path)) < 100:
        return path, None
    short = Path(tempfile.mkdtemp(prefix="tstb"))
    return short / "browser.sock", short


@asynccontextmanager
async def fake_host(tmp_path: Path, handler: Handler) -> AsyncIterator[FakeHost]:
    """A running :class:`FakeHost` on a short socket path."""
    path, cleanup = short_socket_path(tmp_path)
    host = FakeHost(path, handler)
    await host.start()
    try:
        yield host
    finally:
        await host.stop()
        if cleanup is not None:
            shutil.rmtree(cleanup, ignore_errors=True)


def ok(**fields: Any) -> dict[str, Any]:
    return {"ok": True, **fields}


def refuse(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "code": code, "message": message}


class PageHost:
    """A stateful host: tabs with addresses, Stop, password hosts and sign-in forms.

    Pass it as a :func:`fake_host` handler. It answers every op the way the
    real host's contract says, and keeps what ``fill_login`` was sent so a
    test can prove the password reached the host and nowhere else.
    """

    def __init__(self) -> None:
        self.urls: dict[str, str] = {}
        self.stopped: set[str] = set()
        self.password_hosts: list[str] = []
        self.downloads: dict[str, list[str]] = {}
        self.read_access: dict[str, str | None] = {}
        # What the page's form shows: both fields, the username only, or none.
        self.form: list[str] = ["username", "password"]
        self.filled: list[tuple[str, str]] = []
        self.eval_value: object = None

    def __call__(self, request: dict[str, Any]) -> object:
        op, tab = request["op"], request.get("tab")
        if op == "status":
            rows = [
                {"tab": t, "url": u, "title": "", "loading": False, "stopped": t in self.stopped,
                 "downloads": self.downloads.get(t, [])}
                for t, u in self.urls.items()
            ]  # fmt: skip
            return ok(platform="macos", tabs=rows, password_hosts=self.password_hosts)
        if op == "close":
            self.urls.pop(str(tab), None)
            return ok()
        if tab in self.stopped:
            return refuse("stopped", "The person stopped the browser for this chat.")
        if op == "open":
            self.urls[str(tab)] = request["url"]
            self.read_access[str(tab)] = request.get("read_access")
            return ok(url=request["url"], title="", loading=False)
        if tab not in self.urls:
            return refuse("no_tab", "no such tab")
        return self._on_page(op, str(tab), request)

    def _on_page(self, op: str, tab: str, request: dict[str, Any]) -> object:
        if op == "fill_login":
            if not self.form:
                return refuse("no_form", "There is no sign-in form on this page.")
            self.filled.append((request["username"], request["password"]))
            return ok(filled=list(self.form))
        if op == "eval":
            return ok(value=self._eval(str(request["script"]), tab))
        if op == "snapshot":
            return ok(png=TINY_PNG_B64, width=1, height=1)
        if op == "click":
            return ok(focused="input")
        if op == "keys":
            return ok(typed=len(request.get("text", "")))
        if op == "go":
            return ok(url=self.urls[tab], title="", loading=False)
        return refuse("bad_request", f"unknown op {op}")

    def _eval(self, script: str, tab: str) -> object:
        """What the shared page scripts would answer on a plain page."""
        if "text_chars" in script:
            return {"url": self.urls[tab], "title": "Page", "text": "Hello", "text_chars": 5}
        if "scrollTop" in script:
            return {"dx": 0, "dy": 0}
        if "querySelector(selector)" in script:
            return True
        return self.eval_value


class MemoryKeychain:
    """The saved-login keychain seams, in memory (the suite never touches the real one)."""

    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def install(self, monkeypatch: Any) -> MemoryKeychain:
        monkeypatch.setattr("tstd.keychain.store_browser_login", self.store)
        monkeypatch.setattr("tstd.keychain.get_browser_login", self.get)
        monkeypatch.setattr("tstd.keychain.delete_browser_login", self.delete)
        return self

    async def store(self, account: str, secret: str) -> None:
        self.items[account] = secret

    async def get(self, account: str) -> str:
        from tstd.keychain import KeychainNotFound

        if account not in self.items:
            raise KeychainNotFound(account)
        return self.items[account]

    async def delete(self, account: str) -> None:
        self.items.pop(account)
