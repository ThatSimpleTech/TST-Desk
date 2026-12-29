#!/usr/bin/python3
"""A stand-in for Google Chrome in the box: the person's computer has a browser.

It speaks Chrome's control protocol on the descriptors 3 and 4 and has no page of its own to
draw: it asks the engine for the page's file, as Chrome does, or a server of this computer for
its page, and knows three kinds of code.
``while (true) {}`` never ends, ``... includes('x')`` is whether the page's text has x, and
what the engine asks for itself gets an answer that fits. ``~/browser.txt`` tells what it did.

A job gives it to the person with ``j.program("google-chrome", BROWSER)``.
"""

import base64
import html
import json
import os
import re
import struct
import sys
import urllib.request
import zlib
from pathlib import Path
from typing import Any

ENDLESS = "while (true) {}"


def picture(width: int = 8, height: int = 6) -> str:
    """A small white picture."""

    def part(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    head = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    rows = zlib.compress((b"\0" + b"\xff" * width) * height)
    png = b"\x89PNG\r\n\x1a\n" + part(b"IHDR", head) + part(b"IDAT", rows) + part(b"IEND", b"")
    return base64.b64encode(png).decode()


class Browser:
    def __init__(self) -> None:
        self.made = 0
        self.target: dict[str, str] = {}  # of each session
        self.page: dict[str, str] = {}
        self.address: dict[str, str] = {}
        self.opening: dict[str, dict[str, Any]] = {}
        self.endless: dict[str, int] = {}

    def tell(self, **message: object) -> None:
        left = json.dumps({k: v for k, v in message.items() if v is not None}).encode() + b"\0"
        while left:
            left = left[os.write(4, left) :]

    def new(self, kind: str) -> str:
        self.made += 1
        return f"{kind}-{self.made}"

    def did(self, what: str) -> None:
        with open(Path.home() / "browser.txt", "a", encoding="utf-8") as told:
            told.write(what + "\n")

    def run(self) -> None:
        buffer = b""
        while chunk := os.read(3, 1 << 16):
            *messages, buffer = (buffer + chunk).split(b"\0")
            for message in map(json.loads, messages):
                session = message.get("sessionId")
                result = self.answer(message, message["method"], message.get("params", {}))
                if result is not None:
                    self.tell(id=message["id"], sessionId=session, result=result)

    def answer(
        self, message: dict[str, Any], method: str, asked: dict[str, Any]
    ) -> dict[str, Any] | None:
        session = message.get("sessionId", "")
        if method == "Browser.getVersion":
            return {"product": "Chrome/159.0.1.2"}
        if method == "Target.createBrowserContext":
            return {"browserContextId": self.new("profile")}
        if method == "Target.createTarget":
            return {"targetId": self.new("page")}
        if method == "Target.attachToTarget":
            session = self.new("session")
            self.target[session] = asked["targetId"]
            return {"sessionId": session}
        if method == "Target.disposeBrowserContext":
            self.did("closed the page")
        if method == "Page.captureScreenshot":
            return {"data": picture()}
        if method == "Page.navigate":
            return self.open(message, session, asked["url"])
        if method == "Fetch.fulfillRequest":
            self.opened(session, asked)
        if method == "Runtime.evaluate":
            return self.value(message, session, asked["expression"])
        if method == "Runtime.terminateExecution" and session in self.endless:
            ended = {"code": -32000, "message": "Execution was terminated"}
            self.tell(id=self.endless.pop(session), sessionId=session, error=ended)
        return {}

    def open(self, message: dict[str, Any], session: str, address: str) -> dict[str, Any] | None:
        frame = self.target[session]
        self.address[session], self.page[session] = address, ""
        if address == "about:blank":
            return self.shown(session, 200)
        self.opening[session] = message
        if re.match(r"http://(localhost|127\.0\.0\.1)[:/]", address):
            with urllib.request.urlopen(address, timeout=10) as got:
                body = base64.b64encode(got.read()).decode()
                self.opened(session, {"body": body, "responseCode": got.status})
            return None
        request = {"url": address, "method": "GET", "headers": {}}
        paused = {"requestId": self.new("ask"), "request": request, "frameId": frame}
        self.event(session, "Fetch.requestPaused", resourceType="Document", **paused)
        return None

    def opened(self, session: str, given: dict[str, Any]) -> None:
        message = self.opening.pop(session, None)
        if message is None:
            return
        text = base64.b64decode(given.get("body", "")).decode("utf-8", "replace")
        self.page[session] = html.unescape(re.sub(r"<[^>]*>", "", text)).strip()
        self.did(f"opened {self.address[session].rpartition('/')[2]}: {self.page[session]}")
        result = self.shown(session, given["responseCode"])
        self.tell(id=message["id"], sessionId=session, result=result)

    def shown(self, session: str, status: int) -> dict[str, Any]:
        frame = self.target[session]
        answer = {"type": "Document", "frameId": frame, "response": {"status": status}}
        self.event(session, "Page.frameStartedLoading", frameId=frame)
        self.event(session, "Network.responseReceived", **answer)
        self.event(session, "Page.frameStoppedLoading", frameId=frame)
        return {"frameId": frame, "loaderId": self.new("load")}

    def event(self, session: str, method: str, **params: object) -> None:
        self.tell(sessionId=session, method=method, params=params)

    def value(self, message: dict[str, Any], session: str, code: str) -> dict[str, Any] | None:
        value: object = True
        if code == ENDLESS:
            self.endless[session] = message["id"]
            self.did("runs without an end")
            return None
        if wanted := re.search(r"\.includes\('(.*)'\)$", code):
            value = wanted[1] in self.page.get(session, "")
        elif "webgl" in code:
            value = "A card"
        elif "scrollWidth" in code:
            value = {"url": self.address[session], "title": "", "width": 1280, "height": 720}
        return {"result": {"type": "object", "value": value}}


if __name__ == "__main__":
    if "--version" in sys.argv:
        print("Google Chrome 159.0.1.2")
    else:
        Browser().run()
