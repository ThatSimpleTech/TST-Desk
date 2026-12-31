"""A stand-in for Chrome: answers its control protocol on the descriptors 3 and 4 (TD-5591).

Run as a program by the driver itself. What it does is read from the
environment variable ``STAND_IN`` (JSON), and every request it gets is
written down in the file named there, for the test to read.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from tstd.browser import chrome_scripts as scripts
from tstd.browser.page_scripts import SELECTOR_FN
from tstd.browser.protocol import TINY_PNG_B64

OWN = {
    scripts.RENDERER_FN: "renderer",
    scripts.MEASURE_FN: "measure",
    scripts.SETTLED_FN: "settled",
    scripts.MATCHES_FN: "matches",
    scripts.FIND_FN: "find",
    scripts.FOCUSED_FN: "focused",
    scripts.SHOWS_FN: "shows",
    SELECTOR_FN: "matches",
}


class StandIn:
    def __init__(self, plan: dict[str, Any], flags: list[str]) -> None:
        self.plan = plan
        self.count = 0
        self.address: dict[str, str] = {}
        self.targets: dict[str, str] = {}
        self.endless: dict[str, int] = {}
        #: Sessions that no longer answer anything.
        self.deaf: set[str] = set()
        self.inspector: set[str] = set()
        way = "vulkan" if "--use-angle=vulkan" in flags else "plain"
        self.way = "software" if "--disable-gpu" in flags else way
        self.log = open(plan["log"], "a", encoding="utf-8")  # noqa: SIM115
        self.note({"started": self.way, "pid": os.getpid(), "flags": flags})

    def note(self, what: dict[str, Any]) -> None:
        self.log.write(json.dumps(what) + "\n")
        self.log.flush()

    def tell(self, message: dict[str, Any]) -> None:
        left = json.dumps(message).encode() + b"\0"
        while left:
            left = left[os.write(4, left) :]

    def event(self, session: str, method: str, **params: Any) -> None:
        self.tell({"sessionId": session, "method": method, "params": params})

    def new(self, kind: str) -> str:
        self.count += 1
        return f"{kind}-{self.count}"

    def run(self) -> None:
        buffer = b""
        while chunk := os.read(3, 1 << 16):
            *lines, buffer = (buffer + chunk).split(b"\0")
            for line in lines:
                message = json.loads(line)
                self.note(
                    {k: message[k] for k in ("method", "params", "sessionId") if k in message}
                )
                self.answer(message)
        if self.plan.get("stays"):
            while True:
                pass

    def answer(self, message: dict[str, Any]) -> None:
        method, params = message["method"], message["params"]
        session = message.get("sessionId", "")
        if session in self.deaf:
            return
        do = getattr(self, "on_" + method.replace(".", "_"), None)
        result = do(message["id"], session, params) if do else {}
        if isinstance(result, str):
            self.tell({"id": message["id"], "error": {"code": -32000, "message": result}})
        elif result is not None:
            self.tell({"id": message["id"], "result": result})

    def on_Browser_getVersion(self, *_: Any) -> dict[str, Any]:
        return {"product": f"Chrome/{self.plan.get('version', '1.2.3.4')}"}

    def on_Target_createBrowserContext(self, *_: Any) -> dict[str, Any]:
        return {"browserContextId": self.new("jar")}

    def on_Target_createTarget(self, *_: Any) -> dict[str, Any]:
        return {"targetId": self.new("tab")}

    def on_Target_attachToTarget(self, _id: int, _s: str, params: dict[str, Any]) -> dict[str, Any]:
        session = self.new("session")
        self.targets[session] = params["targetId"]
        return {"sessionId": session}

    def on_Target_getTargetInfo(self, *_: Any) -> dict[str, Any]:
        return {"targetInfo": {"url": "http://a.test/", "title": "A"}}

    def on_Page_captureScreenshot(self, *_: Any) -> Any:
        if self.plan.get("no_picture"):
            return "Unable to capture screenshot"
        return {"data": TINY_PNG_B64}

    def on_Page_navigate(self, _id: int, session: str, params: dict[str, Any]) -> Any:
        address = params["url"]
        frame = self.targets[session]
        if "nobody" in address:
            return {"frameId": frame, "errorText": "net::ERR_CONNECTION_REFUSED"}
        if "dies" in address:
            os._exit(3)
        if "garbage" in address:
            os.write(4, b"this is not JSON\0")
            return None
        self.address[session] = address
        self.event(session, "Page.frameStartedLoading", frameId=frame)
        self.event(
            session,
            "Network.responseReceived",
            type="Document",
            frameId=frame,
            response={"status": 404 if "missing" in address else 200},
        )
        if "breaks" in address:
            wrong = {"type": "object", "subtype": "error", "description": "TypeError: no root"}
            place = {"url": address, "lineNumber": 0, "columnNumber": 6}
            thrown = {"exceptionId": 1, "text": "Uncaught", "exception": wrong, **place}
            self.event(session, "Runtime.exceptionThrown", exceptionDetails=thrown)
        if self.plan.get("not_let", 0) > 0 and address != "about:blank":
            self.plan["not_let"] -= 1
            self.not_let(session)
        if "waits" in address:
            for number, kind, part in (("1", "Image", "pic.png"), ("2", "Fetch", "news.json")):
                asked = {"url": f"{address}{part}"}
                self.event(
                    session,
                    "Network.requestWillBeSent",
                    requestId=number,
                    type=kind,
                    frameId=frame,
                    request=asked,
                )
        elif "hangs" not in address:
            self.event(session, "Page.frameStoppedLoading", frameId=frame)
        return {"frameId": frame, "loaderId": self.new("load")}

    def on_Page_reload(self, _id: int, session: str, _params: Any) -> dict[str, Any]:
        self.on_Page_navigate(0, session, {"url": self.address[session]})
        return {}

    def on_Inspector_enable(self, _id: int, session: str, _params: Any) -> dict[str, Any]:
        self.inspector.add(session)
        return {}

    def on_Page_crash(self, _id: int, session: str, _params: Any) -> None:
        self.deaf.add(session)
        if session in self.inspector:
            self.event(session, "Inspector.targetCrashed")
        return None

    def not_let(self, session: str) -> None:
        """The page asks a server on this computer for something, and Chrome says no."""
        refused = {"corsError": "LocalNetworkAccessPermissionDenied", "failedParameter": ""}
        failed = {"type": "Fetch", "errorText": "net::ERR_FAILED", "corsErrorStatus": refused}
        entry = {"source": "network", "level": "error", "text": "net::ERR_FAILED"}
        entry["url"] = "http://127.0.0.1:3000/news"
        self.event(session, "Log.entryAdded", entry=entry)
        self.event(session, "Network.loadingFailed", requestId="7", **failed)

    def on_Runtime_evaluate(self, number: int, session: str, params: dict[str, Any]) -> Any:
        code = params["expression"]
        for function, name in OWN.items():
            if code.startswith(f"({function})("):
                arg = json.loads(code[len(function) + 3 : -1] or "null")
                return {"result": {"type": "object", "value": self.own(name, session, arg)}}
        if code in ("while (true) {}", "never()"):
            if code == "while (true) {}":
                self.endless[session] = number
            return None
        if code == "deaf()":
            self.deaf.add(session)
            return None
        if code == "crash()":
            self.event(session, "Inspector.targetCrashed")
            self.tell(
                {
                    "method": "Target.targetCrashed",
                    "params": {"targetId": self.targets[session], "status": "crashed"},
                }
            )
            return None
        given = self.plan.get("code", {}).get(code, True)
        if isinstance(given, dict) and "throws" in given:
            wrong = {"type": "object", "subtype": "error", "description": given["throws"]}
            return {"result": wrong, "exceptionDetails": {"text": "Uncaught", "exception": wrong}}
        return {"result": {"type": type(given).__name__, "value": given}}

    def on_Runtime_terminateExecution(self, _id: int, session: str, _params: Any) -> dict[str, Any]:
        if (number := self.endless.pop(session, None)) is not None:
            self.tell({"id": number, "error": {"code": -32000, "message": "terminated"}})
        return {}

    def own(self, name: str, session: str, arg: Any) -> Any:
        if name == "renderer":
            return self.plan.get("draws", {}).get(self.way, "")
        if name == "measure":
            size = {"width": 500, "height": 900}
            return {"url": self.address.get(session, "about:blank"), "title": "A page", **size}
        if name == "matches":
            return arg in self.plan.get("matches", [])
        if name == "shows":
            return self.plan.get("shows", True)
        if name == "find":
            spots = self.plan.get("find", {}).get(arg) or [{"found": 0, "known": ["Buy"]}]
            return spots.pop(0) if len(spots) > 1 else spots[0]
        return True


if __name__ == "__main__":
    plan = json.loads(os.environ["STAND_IN"])
    if plan.get("says"):
        sys.stderr.write(plan["says"])
        sys.stderr.flush()
        sys.exit(1)
    if (once := plan.get("fails_once")) and not Path(once).exists():
        Path(once).touch()
        sys.exit("a bad day")
    if plan.get("chatters"):
        sys.stderr.write(plan["chatters"])
        sys.stderr.flush()
    StandIn(plan, sys.argv[1:]).run()
