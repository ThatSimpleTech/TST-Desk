"""A look at the project's page in a run with the network off (TD-5592), in a real Chrome.

Only servers on this computer's loopback are asked for, also by the browser that has a net.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tstd.boundary_config import BoundaryConfig, BoundarySection
from tstd.browser import ChromeBrowser, chrome
from tstd.browser.chrome_find import find_browser
from tstd.browser.chrome_start import NO_NET, flags_for
from tstd.session import Session
from tstd.tools.browser_check import NET_OFF, browser_check
from tstd.tools.results import HandlerRefusal

real_chrome = [
    pytest.mark.real_browser,
    pytest.mark.skipif(not find_browser(), reason="no Chrome, Edge, Chromium or Brave here"),
]


class Loopback:
    """Counts whoever comes, over IPv4, IPv6 and UDP."""

    def __init__(self) -> None:
        self.port = 0
        self.came: list[str] = []

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        line = (await reader.readline()).decode("latin-1").split()
        self.came.append(line[1] if len(line) > 1 else "?")
        body = b"<title>Reached</title>ok"
        writer.write(
            b"HTTP/1.1 200 OK\r\nAccess-Control-Allow-Origin: *\r\nContent-Type: text/html\r\n"
            b"Connection: close\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)
        )
        await writer.drain()
        writer.close()


class Datagrams(asyncio.DatagramProtocol):
    def __init__(self, came: list[str]) -> None:
        self.came = came

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self.came.append("datagram")


@pytest.fixture
async def loopback() -> AsyncIterator[Loopback]:
    here = Loopback()
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        here.port = one.getsockname()[1]
    servers = [await asyncio.start_server(here.serve, "127.0.0.1", here.port)]
    if socket.has_ipv6:
        servers.append(await asyncio.start_server(here.serve, "::1", here.port))
    loop = asyncio.get_running_loop()
    udp, _ = await loop.create_datagram_endpoint(
        lambda: Datagrams(here.came), local_addr=("127.0.0.1", here.port)
    )
    yield here
    udp.close()
    for server in servers:
        server.close()


@pytest.fixture(autouse=True)
def _software(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chrome, "ways_to_draw", lambda: ("software",))


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    made = tmp_path / "project"
    made.mkdir()
    (made / "own.js").write_text("window.own = 'from the folder'", encoding="utf-8")
    return made


@pytest.fixture
async def browser(tmp_path: Path) -> AsyncIterator[ChromeBrowser]:
    made = ChromeBrowser(tmp_path / "data")
    yield made
    await made.aclose()


def run_with(folder: Path, *hosts: str) -> Session:
    """An unattended run, whose network is off without *hosts*."""
    session = Session(str(folder))
    session.autonomy = True
    session.boundary_config = BoundaryConfig(boundary=BoundarySection(network=list(hosts)))
    return session


WAYS = """
const at = location.hash.slice(1), web = "http://127.0.0.1:" + at;
window.done = [];
const add = (tag, name, where) => {
  const made = document.createElement(tag);
  made[tag === "link" ? "href" : "src"] = web + "/" + where;
  if (tag === "link") made.rel = name;
  document.head.append(made);
};
add("link", "preconnect", "");
add("link", "stylesheet", "css");
add("img", "", "img");
add("script", "", "script");
const frame = document.createElement("iframe");
frame.src = web + "/frame";
document.body.append(frame);
const tried = (work) => work().then(() => done.push("ok"), () => done.push("no"));
const opened = (made) => new Promise((yes, no) => { made.onopen = yes; made.onerror = no; });
tried(() => fetch(web + "/fetch"));
tried(() => fetch(`http://[::1]:${at}/six`));
tried(() => fetch(`http://localhost:${at}/name`));
tried(async () => navigator.sendBeacon(web + "/beacon", "x"));
tried(() => opened(new WebSocket(`ws://127.0.0.1:${at}/socket`)));
tried(() => opened(new EventSource(web + "/events")));
const inside = `fetch("${web}/worker").then(() => postMessage(1), () => postMessage(0))`;
const worker = new Worker(URL.createObjectURL(new Blob([inside])));
tried(() => new Promise((yes) => { worker.onmessage = yes; }));
tried(async () => {
  const call = new RTCPeerConnection({iceServers: [{urls: `stun:127.0.0.1:${at}`}]});
  call.createDataChannel("x");
  await call.setLocalDescription(await call.createOffer());
});
"""


def ways_out(folder: Path) -> None:
    """A page that tries whatever a page can reach another program with."""
    (folder / "ways.js").write_text(WAYS, encoding="utf-8")
    (folder / "index.html").write_text(
        "<!doctype html><title>Mine</title><script src=own.js></script>"
        "<body><h1>Mine</h1><script src=ways.js></script>",
        encoding="utf-8",
    )


STEPS = [
    {"run": "await new Promise(r => setTimeout(r, 1500)); return done.length"},
    {"expect": "own === 'from the folder'"},
]


@pytest.mark.parametrize("off", [True, False], ids=["net-off", "net-on"])
async def test_a_page_reaches_nothing_but_its_folder(
    folder: Path, browser: ChromeBrowser, loopback: Loopback, off: bool
) -> None:
    ways_out(folder)
    opens = f"{folder}/index.html#{loopback.port}"
    session = run_with(folder, *([] if off else ["example.com"]))
    out = await browser_check(session, browser, open=opens, steps=STEPS)
    assert out.check_code == 0, out
    assert '"Mine"' in out.text
    assert (NET_OFF in out.text) is off
    if off:
        assert loopback.came == []
        # The errors name what the page asked for in vain.
        assert f"127.0.0.1:{loopback.port}/fetch" in out.text
    else:
        ways = {"/css", "/img", "/frame", "/script", "/fetch", "/six", "/name", "/beacon"}
        assert ways | {"/socket", "/events", "/worker", "datagram"} <= set(loopback.came)


async def test_a_step_cannot_lead_it_out(
    folder: Path, browser: ChromeBrowser, loopback: Loopback
) -> None:
    at = f"http://127.0.0.1:{loopback.port}"
    (folder / "index.html").write_text(f"<title>Mine</title><a href='{at}/link'>Out</a>")
    go = {"run": f"open('{at}/popup'); location.href = '{at}/gone'"}
    for step in ({"click": "Out"}, go):
        await browser_check(run_with(folder), browser, open=str(folder), steps=[step])
        await asyncio.sleep(0.5)
    assert loopback.came == []
    # And the browser with a net is another one.
    assert browser.is_running is False and browser.without_net().is_running is True
    with pytest.raises(HandlerRefusal):
        await browser_check(run_with(folder, "example.com"), browser)


async def test_it_ends_with_the_other(folder: Path, browser: ChromeBrowser, tmp_path: Path) -> None:
    (folder / "index.html").write_text("<title>Mine</title>")
    session = run_with(folder)
    await browser_check(session, browser, open=str(folder))
    shut = browser.without_net()
    await browser.forget(session.id)
    assert shut.is_running is False
    await browser_check(session, browser, open=str(folder))
    await browser.aclose()
    assert shut.is_running is False
    assert list((tmp_path / "data").rglob("profile")) == []


for _test in (
    test_a_page_reaches_nothing_but_its_folder,
    test_a_step_cannot_lead_it_out,
    test_it_ends_with_the_other,
):
    for _mark in real_chrome:
        _mark(_test)


def test_the_browser_without_a_net_goes_nowhere_by_name_or_number() -> None:
    assert not set(NO_NET) & set(flags_for("software"))
    assert "--proxy-bypass-list=<-loopback>" in NO_NET  # or servers here were asked directly
    assert "--host-resolver-rules=MAP * ~NOTFOUND" in NO_NET
