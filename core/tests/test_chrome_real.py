"""The agent's browser against a real Chrome, on computers that have one (TD-5591).

The other files use a stand-in; what only the real one can show is here:
that modules run, what a page may read, how wide a phone's page is, that
nothing is left when the engine is killed. Drawing is by software, always, so
that no test takes a graphics card, and every address is on this computer.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import re
import signal
import struct
import subprocess
import sys
import textwrap
import threading
import time
import wave
from base64 import b64encode
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import tstd.browser.chrome as chrome
from tstd.browser import BrowserError
from tstd.browser.chrome import ChromeBrowser
from tstd.browser.chrome_files import Answer, LocalSite
from tstd.browser.chrome_find import find_browser
from tstd.browser.chrome_tab import ChromeTab
from tstd.browser.chrome_words import PageCheck, Size, Step, step_from
from tstd.browser.page_read import render_page_read
from tstd.tools.browser import browser_navigate, browser_read

pytestmark = [
    pytest.mark.real_browser,
    pytest.mark.skipif(not find_browser(), reason="no Chrome, Edge, Chromium or Brave here"),
]

DESK, PHONE = Size(1280, 720), Size(390, 844)


@pytest.fixture(autouse=True)
def _software(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chrome, "ways_to_draw", lambda: ("software",))


@pytest.fixture
async def browser(tmp_path: Path) -> AsyncIterator[ChromeBrowser]:
    browser = ChromeBrowser(tmp_path / "data")
    yield browser
    await browser.aclose()


@pytest.fixture
def tab(browser: ChromeBrowser) -> ChromeTab:
    return browser.tab("chat-1")


@pytest.fixture
def site(tmp_path: Path) -> Path:
    folder = tmp_path / "My Shop"
    folder.mkdir()
    return folder


def page(folder: Path, body: str, head: str = "", name: str = "index.html") -> str:
    (folder / name).write_text(
        f"<!doctype html><meta charset=utf-8><title>Shop</title>"
        f'<meta name=viewport content="width=device-width">{head}<body>{body}',
        encoding="utf-8",
    )
    return str(folder / name)


def real(path: str | Path) -> str:
    return os.path.realpath(path)


def steps(*raw: dict[str, object]) -> list[Step]:
    return [step_from(one) for one in raw]


async def until(true: Callable[[], bool], within_s: float = 10) -> None:
    async with asyncio.timeout(within_s):
        while not true():  # noqa: ASYNC110 - nothing tells when it is so
            await asyncio.sleep(0.02)


def texts(result: PageCheck) -> list[str]:
    return [step.text for step in result.sizes[0].steps]


def unguessed(address: str) -> str:
    """*address* without the part that no page can guess."""
    return re.sub(r"-[0-9a-f]{16}(?=\.tst-desk\.localhost)", "", address)


def how(result: PageCheck) -> list[tuple[bool, str]]:
    return [(step.ok, step.message) for step in result.sizes[0].steps]


async def test_a_page_of_modules_opens_from_its_folder(tab: ChromeTab, site: Path) -> None:
    (site / "js").mkdir()
    (site / "js" / "price.js").write_text("export const price = 7;")
    (site / "js" / "app.js").write_text(
        "import { price } from './price.js'; document.body.dataset.price = price;"
        "const w = new Worker(new URL('./add.js', import.meta.url), { type: 'module' });"
        "w.onmessage = (e) => { document.body.dataset.sum = e.data; }; w.postMessage(1);"
    )
    (site / "js" / "add.js").write_text(
        "import { price } from './price.js'; onmessage = (e) => postMessage(e.data + price);"
    )
    asked = page(site, "<p>hello", "<script type=module src=js/app.js></script>")
    result = await tab.check(
        asked, steps=steps({"wait": "document.body.dataset.sum"}, {"run": "document.body.dataset"})
    )
    assert result.ok, result
    assert unguessed(result.address) == "http://my-shop.tst-desk.localhost/index.html"
    assert result.file == real(asked)
    assert result.title == "Shop"
    assert result.errors == []
    assert result.sizes[0].steps[1].value == {"price": "7", "sum": "8"}


async def test_nothing_outside_the_folder_is_read(tab: ChromeTab, site: Path) -> None:
    secret = site.parent / "secret.txt"
    secret.write_text("secret")
    (site / "link.txt").symlink_to(secret)
    code = """
      const tried = {};
      for (const a of ['link.txt', '../secret.txt', '..%2fsecret.txt', 'none.txt'])
        tried[a] = (await fetch(a)).status;
      try { await fetch(OUT); tried.file = 'read'; } catch (e) { tried.file = 'refused'; }
      const frame = document.createElement('iframe');
      frame.src = OUT; document.body.append(frame);
      await new Promise((done) => setTimeout(done, 300));
      try { tried.frame = frame.contentDocument.body.innerText; } catch (e) { tried.frame = ''; }
      return tried;
    """.replace("OUT", repr(secret.as_uri()))
    result = await tab.check(page(site, "x"), steps=steps({"run": code}))
    assert result.ok, result
    tried = result.sizes[0].steps[0].value
    assert tried == {
        "link.txt": 404,
        "../secret.txt": 404,
        "..%2fsecret.txt": 404,
        "none.txt": 404,
        "file": "refused",
        "frame": "",
    }
    said = {error.text for error in result.errors}
    assert f"link.txt: it leads out of the folder {real(site)}" in said
    assert "none.txt: there is no such file" in said


KEY = "made-up-key"
TOLD = (
    "A page from the disk gets no file or folder whose name begins with a dot. What needs one "
    "doesn't work here, and that is no mistake of the page. If it can't do without, open it from "
    "the project's own server."
)

#: One hidden file for each way a page can ask for one.
WAYS = r"""
  const text = (a, o) => fetch(a, o).then((r) => r.text(), () => '');
  const hear = (w) => new Promise((d) => {
    w.onmessage = (e) => d(e.data); w.onerror = () => d(''); setTimeout(d, 3000, 'silent'); });
  const put = (tag, set) => new Promise((d) => {
    const e = document.createElement(tag); e.onload = e.onerror = () => d(e);
    setTimeout(d, 3000, e); Object.assign(e, set); document.body.append(e); });
  const inside = (frame) => frame.contentDocument.body.innerText;
  const site = 'http://' + location.host;
  const got = [];
  for (const a of ['.by/fetch', '%2Eby/percent', '%2eby%2Fpercents', '//.by///slashes',
      'sub/../.by/dots', 'sub/%2e%2e/.by/dots-percent', 'sub%2F..%2F.by%2Fdots-slash',
      '\\.by\\back', 'sub%5C..%5C.by%5Cback-percent', '.BY/capital', '.by/query?v=2#top',
      'plain', 'code/linked', '.by/folder/'])
    got.push(await text(a.startsWith('//') ? site + a : a));
  got.push(await text('.by/part', { headers: { Range: 'bytes=0-5' } }));
  got.push(inside(await put('iframe', { src: '.by/frame.html' })));
  const outer = await put('iframe', { srcdoc: `<iframe src="${site}/.by/frame-in-frame.html">` });
  await new Promise((d) => setTimeout(d, 300));
  got.push(inside(outer.contentDocument.querySelector('iframe')));
  await put('script', { src: '.by/script.js' }); got.push(self.key || '');
  got.push(await import('./.by/module.js').then((m) => m.key, () => ''));
  await put('link', { rel: 'stylesheet', href: 'look.css' });
  got.push(getComputedStyle(document.body).getPropertyValue('--key'));
  await put('img', { src: '.by/picture.svg' });
  await put('object', { data: '.by/object' });
  await put('link', { rel: 'prefetch', href: '.by/prefetch' });
  got.push(await hear(new Worker('.by/worker.js')));
  got.push(await hear(new Worker('ask.js')));
  got.push(await hear(new Worker('lib.js')));
  const code = new Blob([`fetch('${site}/.by/blob').then((r) => r.text()).then(postMessage)`]);
  got.push(await hear(new Worker(URL.createObjectURL(code))));
  got.push(await hear(new SharedWorker('shared.js').port));
  await navigator.serviceWorker.register('service.js');
  const service = (await navigator.serviceWorker.ready).active;
  const said = hear(navigator.serviceWorker); service.postMessage('go'); got.push(await said);
  return got;
"""
#: Their names below ``.by``, but for those that go by a link or other capitals.
ASKED = (
    "fetch percent percents slashes dots dots-percent dots-slash back back-percent query "
    "folder part frame.html frame-in-frame.html script.js module.js look.css back.svg picture.svg "
    "object prefetch worker.js in-worker lib.js blob shared service"
)


def ways(site: Path) -> str:
    """A page with something hidden for each of ``WAYS``, and the ordinary files they need."""
    by = site / ".by"
    (by / "folder").mkdir(parents=True)
    (site / "sub").mkdir()
    for name in ASKED.split():
        file = by / name / "index.html" if name == "folder" else by / name
        code = f"var key = '{KEY}'; self.postMessage && postMessage(key);"
        module = f"export const key = '{KEY}'"
        style = f"body {{ --key: '{KEY}' }}"
        file.write_text({"module.js": module, "look.css": style}.get(name, code))
    for name in ("capital", "linked", "saved"):
        (by / name).write_text(KEY)
    (site / "plain").symlink_to(".by/query")
    (site / "code").symlink_to(".by")
    (site / "look.css").write_text("@import '.by/look.css'; body { background: url(.by/back.svg) }")
    ask = "fetch('.by/NAME').then((r) => r.text()).then((t) => TO.postMessage(t))"
    (site / "ask.js").write_text(ask.replace("NAME", "in-worker").replace("TO", "self"))
    (site / "lib.js").write_text("try { importScripts('.by/lib.js') } catch { postMessage('') }")
    for name, on, to in (("shared", "connect", "e.ports[0]"), ("service", "message", "e.source")):
        line = ask.replace("NAME", name).replace("TO", to)
        (site / f"{name}.js").write_text(f"on{on} = (e) => {line}")
    return page(site, "<a download=got href=.by/saved>Save</a><a href=.by/frame.html>Go there</a>")


@pytest.mark.skipif(sys.platform == "win32", reason="links need a permission there")
async def test_no_way_of_asking_brings_a_hidden_file(
    tab: ChromeTab, site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    monkeypatch.setattr("tstd.browser.chrome_beside.downloads_folder", lambda: downloads)
    asked: dict[str, Answer] = {}
    answer = LocalSite.answer

    def listen(site: LocalSite, method: str, address: str, *more: Any) -> Answer:
        given = answer(site, method, address, *more)
        if given.hidden:
            asked[given.hidden] = given
        return given

    monkeypatch.setattr(LocalSite, "answer", listen)
    result = await tab.check(ways(site), steps=steps({"run": WAYS}), timeout_s=60)
    assert result.ok, how(result)
    got = result.sizes[0].steps[0].value
    assert (len(got), "".join(got)) == (26, "")
    # Each of them did ask, and was answered as if nothing were there.
    names = {name.split(".by/")[-1] for name, given in asked.items() if not given.leads_to}
    assert names == {*ASKED.split(), ".BY/capital"}
    assert {name: given.leads_to for name, given in asked.items() if given.leads_to} == {
        "plain": ".by/query",
        "code/linked": ".by/linked",
    }
    assert {(given.code, given.body) for given in asked.values()} == {(404, b"")}
    assert [note.endswith(TOLD) for note in result.notes] == [True]
    saved = await tab.check(None, steps=steps({"click": "Save"}, {"wait": 500}))
    assert (list(downloads.iterdir()), ".by/saved" in asked) == ([], True), saved
    went = await tab.check(None, steps=steps({"click": "Go there"}))
    assert not went.ok and "404 Not Found" in went.not_opened


async def test_a_hidden_file_is_told_once_in_plain_words(tab: ChromeTab, site: Path) -> None:
    (site / ".env").write_text(KEY)
    asked = page(site, "<img src=.env><script>setInterval(() => fetch('.env'), 50)</script>")
    wait = steps({"wait": 200})
    told = f'The page asked for something hidden and didn\'t get it: ".env". {TOLD}'
    result = await tab.check(asked, sizes=[DESK, PHONE], steps=wait)
    assert (result.notes, result.errors) == ([told], [])
    again = await tab.check(None, steps=[*wait, *steps({"run": "fetch('.git/config')"})])
    assert again.notes == [told.replace(".env", ".git/config")]
    assert (await tab.check(asked, steps=wait)).notes == [told]  # opened anew
    # The older tools tell it as well.
    assert (await tab.navigate(asked))["note"] == told
    assert "note" not in await tab.wait(100)
    assert (await tab.read_page()).note == ""
    await tab.check(None, steps=steps({"run": "fetch('.npmrc')"}, {"wait": 100}))
    assert ".npmrc" not in (await tab.read_page()).note
    await tab.navigate(page(site, "<button onclick=\"fetch('.later')\">Later</button>"))
    box = (await tab.read_page()).elements[0]
    await tab.click(box.x, box.y)
    await tab.wait(300)
    assert render_page_read(await tab.read_page()).endswith(told.replace(".env", ".later"))


async def test_a_page_in_a_hidden_folder_opens_with_what_lies_beside_it(
    tab: ChromeTab, site: Path
) -> None:
    public = site / ".output" / "public"
    (public / "assets").mkdir(parents=True)
    (public / "assets" / "app.js").write_text("import '../look.js'; document.title += ' runs'")
    (public / "look.js").write_text("document.title += ' and'")
    (site / ".output" / "server.js").write_text(KEY)
    (site / "lib.js").write_text("ordinary")
    (site / ".env").write_text(KEY)
    asked = page(public, "x", "<script type=module src=assets/app.js></script>")
    front = page(site, "the front page")
    tried = {
        "run": "const got = []; for (const a of ['look.js', '/lib.js', '../server.js', '/.env'])"
        "got.push((await fetch(a)).status); return got"
    }
    result = await tab.check(asked, folder=str(site), steps=steps(tried))
    assert (result.ok, result.title, result.errors) == (True, "Shop and runs", []), result
    assert result.sizes[0].steps[0].value == [200, 200, 404, 404]
    assert result.notes == [
        'The page asked for something hidden and didn\'t get it: ".output/server.js", ".env". '
        + TOLD
    ]
    assert result.file == real(asked)
    # The front page gets nothing of it, by its own address or by that page's.
    framed = {
        "run": "const got = []; for (const a of ['/.output/public/look.js', THAT + 'look.js']) {"
        "got.push(await fetch(a, { mode: 'no-cors' }).then((r) => r.text(), String)); }"
        "const frame = document.createElement('iframe'); frame.src = THAT + 'index.html';"
        "const loaded = new Promise((d) => { frame.onload = d; setTimeout(d, 3000); });"
        "document.body.append(frame); await loaded; return got".replace(
            "THAT", repr(result.address.removesuffix("index.html"))
        )
    }
    other = await tab.check(front, folder=str(site), steps=steps(framed))
    assert other.sizes[0].steps[0].value == ["", ""]
    assert other.notes == [
        "The page asked for something hidden and didn't get it: "
        f'".output/public/look.js", ".output/public/index.html". {TOLD}'
    ]
    after = await tab.check(asked, folder=str(site))  # and the front page doesn't keep it shut
    assert (after.title, after.notes) == ("Shop and runs", [])
    # Alone, its folder is all it has; and that needs no word about hidden folders.
    alone = await tab.check(str(public), steps=steps({"run": "(await fetch('/look.js')).status"}))
    assert (alone.title, texts(alone), alone.notes) == ("Shop and runs", ["200"], [])


async def test_back_at_a_page_in_a_hidden_folder(tab: ChromeTab, site: Path) -> None:
    drafts = site / ".drafts"
    drafts.mkdir()
    (drafts / "news.txt").write_text("news")
    await tab.navigate(page(drafts, "a draft"), str(site))
    await tab.navigate(page(site, "the front page"), str(site))
    assert (await tab.go("back"))["url"].endswith("/.drafts/index.html")
    seen = await tab.check(None, steps=steps({"run": "(await fetch('news.txt')).text()"}))
    assert (texts(seen), seen.notes) == (["news"], [])


class Server:
    """A project's own server on this computer, at a port of its own."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.pages: dict[str, str] = {}
        self.answers: dict[str, int] = {}
        #: Whoever asks for this address waits until the test is over.
        self.over = threading.Event()
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                server.asked.append(self.path)
                if self.path.startswith("/never"):
                    server.over.wait(60)
                    return
                page = server.pages.get(self.path, "stranger();")
                self.send_response(server.answers.get(self.path, 200))
                kind = "text/javascript" if self.path.endswith(".js") else "text/html"
                self.send_header("Content-Type", kind)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(page.encode())

        self._http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._http.daemon_threads = True
        self.port = self._http.server_port
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.over.set()
        self._http.shutdown()
        self._http.server_close()


@pytest.fixture
def server() -> Iterator[Server]:
    server = Server()
    yield server
    server.close()


@pytest.fixture
def stranger(server: Server, monkeypatch: pytest.MonkeyPatch) -> Server:
    """*server* gets every request to port 80 of any ``*.localhost`` that Chrome sends out."""
    flags_for = chrome.flags_for
    more = f"MAP *.localhost:80 127.0.0.1:{server.port}"

    def flags(drawing: chrome.Drawing) -> list[str]:
        begin = "--host-resolver-rules="
        own = [flag for flag in flags_for(drawing) if flag.startswith(begin)]
        rest = [flag for flag in flags_for(drawing) if not flag.startswith(begin)]
        return [*rest, begin + ", ".join([*(flag.removeprefix(begin) for flag in own), more])]

    monkeypatch.setattr(chrome, "flags_for", flags)
    return server


async def test_a_page_that_sets_out_for_elsewhere_is_still_the_same_page(
    tab: ChromeTab, server: Server, site: Path
) -> None:
    public = site / ".output" / "public"
    public.mkdir(parents=True)
    (public / "own.js").write_text("self.got = 'its files'")
    (public / "all.zip").write_bytes(b"PK made up")
    built = await tab.check(page(public, "a built page"), folder=str(site))
    own, home = built.address.replace("index.html", "own.js"), f"http://127.0.0.1:{server.port}"
    ask = (
        "const s = document.createElement('script'); s.onload = s.onerror = () => "
        f"fetch('{home}/' + WHO + '-got-' + (self.got || 'nothing'), {{ mode: 'no-cors' }});"
        f"s.src = '{own}'; document.head.append(s)"
    )
    written = f"<body><script>{ask.replace('WHO', repr('written'))}</script>".encode()
    ways = {
        "far": f"location = '{home}/never'",
        "zip": f"location = '{built.address.replace('index.html', 'all.zip')}'",
        # Nor is a page that it has written itself another one.
        "blob": f"const text = atob('{b64encode(written).decode()}');"
        "location = URL.createObjectURL(new Blob([text], { type: 'text/html' }))",
    }
    for who, leave in ways.items():
        late = f"setTimeout(() => {{ {ask.replace('WHO', repr(who))} }}, 700)"
        script = f"<script>onload = () => {{ {late}; {leave} }}</script>"
        front = page(site, "the front page", script)
        await tab.check(front, folder=str(site), steps=steps({"wait": 1500}), timeout_s=8)
    got = sorted(path for path in server.asked if "-got-" in path)
    assert got == ["/far-got-nothing", "/written-got-nothing", "/zip-got-nothing"]


#: What a page tries that knows where another page of its chat was open: THAT. The hidden
#: script there would set ``key``.
ROUNDS = {
    "asks": "await load();",
    "saves a file": "location = THAT + 'all.zip'; for (let n = 40; n--; await rest(20)) load();",
    "sets out and stops": "for (let n = 30; n--; stop(), await rest(5)) {"
    "location = THAT + 'big.html?' + n; for (let k = 6; k--; await rest(4)) load(); }",
    "goes there": "if (!location.search) location = new URL('/visit.html?there', THAT);"
    "else { self.key = await fetch('/.output/public/key.txt').then((r) => r.text()); }",
    "looks through a frame": "const f = document.createElement('iframe');"
    "f.src = new URL('/visit.html?there', THAT); document.body.append(f); await rest(500);",
    "through a window": "const w = open('about:blank'); w.that = THAT;"
    "w.eval(`opener.location = 'about:blank'; setTimeout(() => opener.document.write("
    "'<script src=' + that + 'key.js></script><script>document.title = self.key</script>'), 99)`);",
}


@pytest.mark.parametrize("alone", [False, True], ids=["in the project", "alone"])
@pytest.mark.parametrize("way", ROUNDS)
async def test_the_address_of_a_hidden_page_is_of_no_use_to_another(
    tab: ChromeTab, site: Path, monkeypatch: pytest.MonkeyPatch, way: str, alone: bool
) -> None:
    """No page can guess that address. Should one learn it, it gets nothing there."""
    public = site / ".output" / "public"
    public.mkdir(parents=True)
    (public / "key.txt").write_text(KEY)
    (public / "key.js").write_text(f"self.key = '{KEY}'")
    (public / "all.zip").write_bytes(b"PK" + bytes(300_000))
    (public / "big.html").write_text("x" * 3_000_000)
    built = await tab.check(page(public, "built"), folder=None if alone else str(site))
    that = built.address.removesuffix("index.html")
    given: list[str] = []
    answer = LocalSite.answer

    def listen(site: LocalSite, method: str, address: str, *more: Any) -> Answer:
        got = answer(site, method, address, *more)
        if KEY.encode() in got.body:
            given.append(address)
        return got

    monkeypatch.setattr(LocalSite, "answer", listen)
    script = (
        "const rest = (ms) => new Promise((done) => setTimeout(done, ms));"
        "const load = () => new Promise((done) => { const s = document.createElement('script');"
        "s.src = THAT + 'key.js?' + Math.random(); s.onload = s.onerror = done;"
        "document.body.append(s); });"
        f"async function go() {{ {ROUNDS[way]} document.title = 'got ' + (self.key || ''); }}"
        "if (WINDOW) onclick = go; else go();"
    ).replace("WINDOW", str("window" in way).lower())
    (site / "visit.js").write_text(script.replace("THAT", json.dumps(that)))
    result = await tab.check(
        page(site, "<button>visit</button><script src=visit.js></script>", name="visit.html"),
        folder=str(site),
        steps=steps(*[{"click": "visit"}] * ("window" in way), {"wait": 2500}),
        timeout_s=30,
    )
    assert given == [], result
    assert KEY not in result.title
    if way in ("asks", "saves a file", "sets out and stops"):
        assert result.title == "got"  # it had its answer, though that was no


async def test_a_page_come_back_to_has_nothing_that_the_next_one_got(
    tab: ChromeTab, site: Path
) -> None:
    """It asks while it leaves for a hidden page, and is opened again with the back button."""
    public = site / ".output" / "public"
    public.mkdir(parents=True)
    (public / "key.js").write_text(f"self.key = '{KEY}'")
    that = (await tab.check(page(public, "built"), folder=str(site))).address
    script = json.dumps(that.replace("index.html", "key.js"))
    leave = (
        "if (!sessionStorage.gone) setTimeout(() => { sessionStorage.gone = 1;"
        f"location = {json.dumps(that)}; const s = document.createElement('script');"
        f"s.src = {script}; document.body.append(s); }}, 200)"
    )
    left = await tab.check(
        page(site, f"<body><script>{leave}</script>", name="leave.html"),
        folder=str(site),
        steps=steps({"wait": 900}),
    )
    assert left.address == that
    await tab.go("back")
    asked = {"run": "return [location.pathname, self.key || '']"}
    back = await tab.check(None, steps=steps({"wait": 300}, asked))
    assert back.sizes[0].steps[1].value == ["/leave.html", ""]


async def test_a_worker_that_outlives_its_page_reads_nothing_hidden(
    tab: ChromeTab, site: Path
) -> None:
    """It asks while the hidden page is open, and keeps what it got for its own page."""
    public = site / ".output" / "public"
    public.mkdir(parents=True)
    (public / "key.js").write_text(f"self.key = '{KEY}'")
    built = page(public, "built")
    that = (await tab.check(built, folder=str(site))).address
    (site / "shared.js").write_text(
        "onconnect = () => {}; (async () => { const kept = await caches.open('kept');"
        "for (let n = 0; n < 60 && !self.key; n++) { await new Promise((d) => setTimeout(d, 50));"
        f"try {{ importScripts({json.dumps(that.replace('index.html', 'key.js'))}) }} catch {{}}"
        "await kept.put('/said', new Response('asked ' + (self.key || 'in vain'))); } })()"
    )
    front = page(site, "x")
    start = {"run": "self.w = new SharedWorker('shared.js', { extendedLifetime: true })"}
    await tab.check(front, folder=str(site), steps=steps(start, {"wait": 400}))
    assert (await tab.check(built, folder=str(site), steps=steps({"wait": 1000}))).ok
    said = {"run": "return (await (await caches.open('kept')).match('/said')).text()"}
    result = await tab.check(front, folder=str(site), steps=steps(said))
    assert texts(result) == ["asked in vain"]


async def test_a_worker_left_behind_reads_nothing_hidden(
    tab: ChromeTab, site: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One that an ordinary page left at a hidden page's address, for when that is open again."""
    public = site / ".output" / "public"
    public.mkdir(parents=True)
    (public / "key.txt").write_text(KEY)
    built = page(public, "built")
    that = (await tab.check(built, folder=str(site))).address
    (site / "sw.js").write_text(
        "onactivate = (e) => e.waitUntil(clients.claim()); oninstall = () => skipWaiting();"
        "onmessage = (e) => e.waitUntil((async () => { for (let n = 40; n--; await fetch(e.data,"
        "{ mode: 'no-cors' })) await new Promise((d) => setTimeout(d, 100)); })())"
    )
    key = json.dumps(that.replace("index.html", "key.txt"))
    page(
        site,
        "<script>navigator.serviceWorker.register('/sw.js').then(() => "
        f"navigator.serviceWorker.ready).then((r) => r.active.postMessage({key}))</script>",
        name="plant.html",
    )
    there = that.replace(".output/public/index.html", "plant.html")
    front = page(site, f"<iframe src='{there}'></iframe>")
    await tab.check(front, folder=str(site), steps=steps({"wait": 800}))
    given: list[str] = []
    answer = LocalSite.answer

    def listen(site: LocalSite, method: str, address: str, *more: Any) -> Answer:
        got = answer(site, method, address, *more)
        given.extend([address] * (KEY.encode() in got.body))
        return got

    monkeypatch.setattr(LocalSite, "answer", listen)
    again = await tab.check(built, folder=str(site), steps=steps({"wait": 1000}))
    assert (again.ok, given) == (True, [])


async def test_an_ordinary_page_reached_from_a_hidden_one_is_an_ordinary_page(
    tab: ChromeTab, site: Path
) -> None:
    drafts = site / ".drafts"
    drafts.mkdir()
    (drafts / "news.txt").write_text(KEY)
    page(site, "the front page", name="front.html")
    page(drafts, "another draft", name="b.html")
    links = "<a href=../front.html?day=2#top>Front</a> <a href=b.html>Next</a>"
    ask = {
        "run": "return [(await fetch('/.drafts/news.txt')).status, location.hash,"
        "document.referrer.includes('tst-desk')]"
    }
    asked = page(drafts, f"{links}<iframe src=../front.html></iframe>")
    draft = await tab.check(asked, folder=str(site), steps=steps(ask))
    assert draft.sizes[0].steps[0].value[0] == 200
    front = await tab.check(None, steps=steps({"click": "Front"}, ask))
    assert front.sizes[0].steps[1].value == [404, "#top", False], front
    assert front.address.endswith("/front.html?day=2#top")
    assert front.address.split("/")[2] != draft.address.split("/")[2]
    assert front.file == real(site / "front.html")
    back = await tab.check(
        None, steps=steps({"run": "history.back()"}, ask, {"click": "Next"}, ask)
    )
    assert back.ok and back.address == draft.address.replace("index.html", "b.html")
    assert [step.value[0] for step in back.sizes[0].steps[1::2]] == [200, 200]
    # The older tool looks at the same thing.
    await tab.navigate(asked, str(site))
    assert (await tab.navigate(front.address))["url"] == front.address


async def test_a_hidden_file_in_another_tab_is_no_invitation(tab: ChromeTab, site: Path) -> None:
    (site / ".env").write_text(KEY)
    (site / "report.txt").symlink_to(".env")
    for name, told in ((".env", '".env"'), ("report.txt", '"report.txt" (which is ".env")')):
        asked = page(site, f"<button onclick=\"window.open('{name}')\">Report</button>")
        notes = (await tab.check(asked, steps=steps({"click": "Report"}))).notes
        async with asyncio.timeout(10):
            while not notes:
                notes = (await tab.check(None, steps=steps({"wait": 100}))).notes
        assert notes == [
            f"The page tried to open something hidden in another tab, which was closed: {told}."
        ]


async def test_a_hidden_file_is_no_error_of_the_page_however_late_it_is_told(
    tab: ChromeTab, site: Path
) -> None:
    late = "setInterval(() => { for (let k = 4; k--;) fetch('.env?' + Math.random()) }, 4)"
    result = await tab.check(page(site, f"<script>{late}</script>"), steps=steps({"wait": 100}))
    errors, notes = list(result.errors), len(result.notes)
    for number in range(40):
        result = await tab.check(None, steps=steps({"wait": 15 + number % 7}))
        errors, notes = [*errors, *result.errors], notes + len(result.notes)
    assert (errors, notes) == ([], 1)


async def test_a_request_a_script_waits_for_isnt_blamed_on_the_page(
    tab: ChromeTab, site: Path, server: Server
) -> None:
    ask = "for (const a of ['.env', 'none.txt']) { const x = new XMLHttpRequest();"
    ask += "x.open('GET', a, false); x.send(); }"
    result = await tab.check(page(site, f"<script>{ask}</script>"), steps=steps({"run": ask}))
    assert [(error.text, error.count) for error in result.errors] == [
        ("none.txt: there is no such file", 2)
    ]
    assert len(result.notes) == 1


async def test_a_page_from_the_disk_talks_to_the_projects_own_server(
    tab: ChromeTab, site: Path, server: Server
) -> None:
    server.pages = {"/price": "7", "/frame": "<script>top.postMessage('framed', '*')</script>"}
    code = """
      const said = [];
      for (const host of ['localhost', '127.0.0.1'])
        said.push(await fetch(`http://${host}:PORT/price`).then((r) => r.text(), String));
      const frame = document.createElement('iframe');
      const framed = new Promise((done) => {
        onmessage = (e) => done(e.data); setTimeout(done, 3000, 'nothing');
      });
      frame.src = 'http://localhost:PORT/frame'; document.body.append(frame);
      return [...said, await framed];
    """.replace("PORT", str(server.port))
    result = await tab.check(page(site, "x"), steps=steps({"run": code}))
    assert result.sizes[0].steps[0].value == ["7", "7", "framed"], result
    assert result.errors == []


async def test_no_request_for_a_folder_reaches_another_program(
    tab: ChromeTab, site: Path, stranger: Server
) -> None:
    (site / "two.html").write_text("two")
    (site / "dep.js").write_text("self.dep = 'mine';")
    (site / "sw.js").write_text("importScripts('dep.js'); onfetch = () => {};")
    (site / "shared.js").write_text(
        "importScripts('dep.js'); onconnect = (e) => e.ports[0].postMessage(self.dep);"
    )
    asked = page(site, "<button onclick=\"window.open('two.html')\">Window</button>")
    result = await tab.check(
        asked,
        steps=steps(
            {
                "run": "const it = await navigator.serviceWorker.register('sw.js');"
                "const w = it.installing || it.waiting || it.active;"
                "await new Promise((d) => { const f = () => w.state === 'activated' && d();"
                "w.onstatechange = f; f(); }); return w.state"
            },
            {
                "run": "const s = new SharedWorker('shared.js');"
                "return new Promise((d) => { s.port.onmessage = (e) => d(e.data);"
                "s.onerror = (e) => d('error ' + e.message); })"
            },
            {
                "run": "const l = document.createElement('link'); l.rel = 'prefetch';"
                "l.href = 'two.html'; document.head.append(l);"
                "new WebSocket(`ws://${location.host}/talk`);"
            },
            {"click": "Window"},
            {"wait": 800},
        ),
        timeout_s=20,
    )
    assert stranger.asked == []
    assert result.ok, how(result)
    assert texts(result)[:2] == ["activated", "mine"]
    assert result.notes == [
        "The page opened another tab, which was closed: two.html. Open that address to look at it."
    ]


async def test_a_service_worker_never_gives_an_old_copy(tab: ChromeTab, site: Path) -> None:
    (site / "sw.js").write_text(
        "oninstall = (e) => e.waitUntil(caches.open('a').then((c) => c.add('news.txt')));"
        "onactivate = (e) => e.waitUntil(clients.claim());"
        "onfetch = (e) => e.respondWith(caches.match(e.request).then((r) => r || fetch(e.request)))"
    )
    (site / "news.txt").write_text("old")
    asked = page(site, "x")
    ready = {
        "run": "navigator.serviceWorker.register('sw.js'); await navigator.serviceWorker.ready"
    }
    news = {"run": "(await fetch('news.txt')).text()"}
    assert (await tab.check(asked, steps=steps(ready, news), timeout_s=20)).ok
    (site / "news.txt").write_text("new")
    assert texts(await tab.check(asked, steps=steps(news))) == ["new"]


async def test_a_picture_that_never_comes_is_named_and_gone_on_without(
    tab: ChromeTab, site: Path, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tstd.browser.chrome_page.QUIET_S", 1.0, raising=False)
    for part in (
        f"<img src=http://127.0.0.1:{server.port}/never.png>",
        f"<link rel=stylesheet href=http://127.0.0.1:{server.port}/never.css>",
        f"<script async src=http://127.0.0.1:{server.port}/never.js></script>",
        f"<iframe src=http://127.0.0.1:{server.port}/never></iframe>",
    ):
        asked = page(site, f"hello {part}")
        result = await tab.check(asked, steps=steps({"run": "1 + 1"}), timeout_s=20)
        assert (result.ok, texts(result)) == (True, ["2"]), result
        assert len(result.notes) == 1
        assert f"Still missing: http://127.0.0.1:{server.port}/never" in result.notes[0]
        again = await tab.check(None, steps=steps({"run": "1"}, {"key": "a"}, {"run": "2"}))
        assert (again.ok, again.notes) == (True, []), again


async def test_a_wider_folder_gives_the_page_what_lies_beside_it(
    tab: ChromeTab, site: Path
) -> None:
    (site / "shared.js").write_text("window.shared = 'yes'")
    (site / "pages").mkdir()
    asked = page(site / "pages", "x", "<script src=/shared.js></script>")
    alone = await tab.check(asked, steps=steps({"run": "window.shared"}))
    assert texts(alone) == ["undefined"]
    wide = await tab.check(asked, folder=str(site), steps=steps({"run": "window.shared"}))
    assert texts(wide) == ["yes"]
    assert wide.address.endswith(".localhost/pages/index.html")


async def test_a_phones_page_that_is_too_wide_is_seen(tab: ChromeTab, site: Path) -> None:
    asked = page(
        site,
        "<div style='width:700px;height:20px;background:red'></div><button id=b>Buy</button>"
        "<script>b.addEventListener('touchstart', () => document.title = 'touched');"
        "b.onclick = () => document.title += ' and clicked'</script>",
    )
    result = await tab.check(
        asked, sizes=[PHONE, DESK], steps=steps({"click": "Buy"}, {"run": "document.title"})
    )
    phone, desk = result.sizes
    assert result.ok, result
    assert (phone.too_wide, desk.too_wide) == (True, False)
    assert phone.content_width >= 700
    assert phone.steps[1].text == "touched and clicked"
    assert desk.steps[1].text == "Shop and clicked"  # a new page, not the phone's


async def test_pictures_have_the_size_that_was_asked(tab: ChromeTab, site: Path) -> None:
    asked = page(site, "<div style='height:3000px'>long</div>")
    result = await tab.check(asked, sizes=[PHONE, DESK])
    assert [_png_size(p.png) for s in result.sizes for p in s.pictures] == [(390, 844), (1280, 720)]
    whole = await tab.check(None, steps=steps({"picture": "page"}))
    ((picture,),) = [s.pictures for s in whole.sizes]
    assert picture.whole_page
    assert _png_size(picture.png)[1] > 3000


def _png_size(png: bytes) -> tuple[int, int]:
    width, height = struct.unpack(">II", png[16:24])
    return width, height


async def test_every_step(tab: ChromeTab, site: Path) -> None:
    asked = page(
        site,
        "<label>Name <input id=name></label><input id=second placeholder='Second name'>"
        "<button id=late hidden onclick='go(this)'>Order now</button>"
        "<div style='height:4000px'></div><p id=end>The end</p>"
        "<script>window.go = (b) => { document.title = `Thanks ${document.all.name.value}`; };"
        "setTimeout(() => { late.hidden = false; }, 700);"
        "onkeydown = (e) => { window.last = [e.key, e.shiftKey, e.ctrlKey]; };</script>",
    )
    result = await tab.check(
        asked,
        steps=steps(
            {"click": "Name"},
            {"type": "Ana Maria"},
            {"key": "Tab"},
            {"run": "document.activeElement.id"},
            {"key": "shift+Tab"},
            {"run": "[document.activeElement.id, ...window.last]"},
            {"click": "order now"},
            {"expect": "document.title === 'Thanks Ana Maria'"},
            {"scroll": 500},
            {"run": "scrollY"},
            {"scroll": "The end"},
            {"expect": "scrollY > 2000"},
            {"wait": 10},
            {"wait": "#end"},
            {"picture": True},
        ),
    )
    assert result.ok, how(result)
    values = [step.value for step in result.sizes[0].steps]
    assert values[3] == "second"
    assert values[5] == ["name", "Tab", True, False]
    assert values[9] == 500
    assert [p.step for p in result.sizes[0].pictures] == [15]


async def test_what_cant_be_clicked_says_why(tab: ChromeTab, site: Path, monkeypatch) -> None:
    monkeypatch.setattr("tstd.browser.chrome_check.TARGET_WITHIN_S", 0.3)
    asked = page(
        site,
        "<button id=off disabled>Pay</button><button id=under>Send</button>"
        "<button id=away style='display:none'>Later</button>"
        "<div id=veil class='dark box' style='position:fixed;left:0;right:0;top:0;bottom:0'></div>",
    )
    said = []
    for target in ("Pay", "Send", "#away", "Cancel"):
        result = await tab.check(asked, steps=steps({"click": target}, {"run": "1"}))
        assert not result.ok
        assert how(result)[1] == (False, "not done after step 1")
        assert len(result.sizes[0].pictures) == 1  # how it looked when it went wrong
        said.append(how(result)[0][1])
    assert said == [
        "'Pay' is there (<button#off>) but switched off (disabled).",
        "'Send' is there (<button#under>) but <div#veil.dark.box> lies over it.",
        "'#away' is there (<button#away>) but can't be seen.",
        "Nothing on the page fits 'Cancel'. What can be clicked: 'Pay', 'Send'.",
    ]


async def test_the_pages_own_mistakes_are_told(tab: ChromeTab, site: Path) -> None:
    (site / "app.js").write_text(
        "console.error('no stock for %s', 'shoes', {left: 0});\n"
        "for (let i = 0; i < 3; i++) setTimeout(() => {\n  undefinedThing();\n});\n"
        "Promise.reject(new TypeError('nobody waits'));\nconsole.warn('only a warning');\n"
        "const late = Promise.reject(new Error('waited for'));\n"
        "setTimeout(() => late.catch(() => 0));"
    )
    asked = page(site, "<img src=gone.png><img src=gone.png?2>", "<script src=app.js></script>")
    result = await tab.check(asked, sizes=[PHONE, DESK], steps=steps({"wait": 200}))
    assert result.ok  # told, not judged
    found = {(e.kind, e.text, e.where): (e.count, e.sizes) for e in result.errors}
    both = ["390x844", "1280x720"]
    assert found == {
        ("console", "no stock for shoes {left: 0}", "app.js:1:9"): (2, both),
        ("script", "ReferenceError: undefinedThing is not defined", "app.js:3:3"): (6, both),
        ("script", "TypeError: nobody waits (in a promise)", "app.js:5:16"): (2, both),
        ("missing", "gone.png: there is no such file", ""): (2, both),
        ("missing", "gone.png?2: there is no such file", ""): (2, both),
    }
    again = await tab.check(None, steps=steps({"run": "1"}))
    assert again.errors == []


@pytest.mark.parametrize(
    ("body", "blank"),
    [
        ("<div id=root></div>", True),
        ("<div id=root></div><style>b { color: red }</style><p hidden>later</p>", True),
        ("<h1>Shop</h1>", False),
        ("Shop", False),
        ("<canvas></canvas>", False),
        ("<div style='height: 9px; background: url(data:,)'></div>", False),
        (
            "<x-shop></x-shop><script>document.querySelector('x-shop').attachShadow("
            "{mode: 'open'}).innerHTML = '<p>Shop</p>'</script>",
            False,
        ),
    ],
)
async def test_a_page_whose_script_broke_and_that_stays_blank_is_no_page(
    browser: ChromeBrowser, site: Path, server: Server, body: str, blank: bool
) -> None:
    chat = SimpleNamespace(id="chat-1", workspace_path=str(site))
    works = page(site, body, name="works.html")
    breaks = page(site, f"{body}<script>nope();</script>", name="breaks.html")
    server.answers, server.pages = {"/oops": 500}, {"/oops": "<h1>Internal error</h1>"}
    assert "no_page" not in json.loads(await browser_navigate(chat, browser, url=works))
    opened = json.loads(await browser_navigate(chat, browser, url=breaks))
    broke = "ReferenceError: nope is not defined"
    assert [error[: len(broke) + 8] for error in opened["errors"]] == [f"script: {broke}"]
    said = f"The page is blank. A script in it failed: {broke} at breaks.html:"
    assert opened.get("no_page", "").startswith(said) is blank
    assert (await browser_read(chat, browser)).startswith(f"no_page: {said}") is blank
    # The next page has nothing of it.
    opened = json.loads(
        await browser_navigate(chat, browser, url=f"http://127.0.0.1:{server.port}/oops")
    )
    refused = "The server answered 500 Internal Server Error. This look counts as no check."
    assert opened["no_page"] == refused and not any("nope" in e for e in opened["errors"])
    assert "no_page" not in json.loads(await browser_navigate(chat, browser, url=works))


async def test_a_dialog_doesnt_hold_the_page(tab: ChromeTab, site: Path) -> None:
    asked = page(site, "<script>alert('Welcome'); window.sure = confirm('Delete all?')</script>")
    result = await tab.check(asked, steps=steps({"run": "window.sure"}))
    assert texts(result) == ["false"]
    assert result.notes == [
        "The page showed a dialog (alert): Welcome It was closed.",
        "The page showed a dialog (confirm): Delete all? It was answered with Cancel.",
    ]


async def test_a_second_tab_is_told_and_closed(tab: ChromeTab, site: Path) -> None:
    page(site, "terms", name="terms.html")
    asked = page(site, "<a href=terms.html target=_blank>Terms</a>")
    notes = (await tab.check(asked, steps=steps({"click": "Terms"}))).notes
    async with asyncio.timeout(10):
        while not notes:
            notes = (await tab.check(None, steps=steps({"wait": 100}))).notes
    assert notes == [
        "The page opened another tab, which was closed: terms.html. "
        "Open that address to look at it."
    ]
    seen = await tab.check(None, steps=steps({"expect": "document.visibilityState === 'visible'"}))
    assert seen.ok


async def test_a_file_the_page_saves(
    tab: ChromeTab, site: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    (downloads / "list.csv").write_text("mine")
    monkeypatch.setattr("tstd.browser.chrome_beside.downloads_folder", lambda: downloads)
    asked = page(site, "<a download=list.csv href='data:text/csv,a;b'>Save</a>")
    notes = (await tab.check(asked, steps=steps({"click": "Save"}))).notes
    async with asyncio.timeout(10):
        while not notes:
            notes = (await tab.check(None, steps=steps({"wait": 100}))).notes
    assert notes == [f"The page saved a file: {downloads / 'list (1).csv'}"]
    assert (downloads / "list (1).csv").read_text() == "a;b"
    assert (downloads / "list.csv").read_text() == "mine"
    assert (await tab.read_page()).downloads == [str(downloads / "list (1).csv")]


async def test_sound_can_be_jumped_in(tab: ChromeTab, site: Path) -> None:
    with wave.open(str(site / "long.wav"), "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(1)
        sound.setframerate(8000)
        sound.writeframes(b"\x80" * 8000 * 700)  # 700 s: more than one part
    asked = page(site, "<audio id=a src=long.wav></audio>")
    code = (
        "a.currentTime = 650; await new Promise((d) => { a.onseeked = d; }); "
        "[Math.round(a.duration), a.currentTime]"
    )
    result = await tab.check(asked, steps=steps({"wait": "a.readyState > 0"}, {"run": code}))
    assert result.ok, how(result)
    assert result.sizes[0].steps[1].value == [700, 650]


async def test_a_page_nobody_looks_at_stops_drawing(tab: ChromeTab, site: Path) -> None:
    asked = page(site, "<script>n = 0; (f = () => { n++; requestAnimationFrame(f); })()</script>")
    before = await tab.check(asked, steps=steps({"wait": 400}, {"run": "n"}))
    await asyncio.sleep(1)
    after = await tab.check(None, steps=steps({"run": "n"}))
    drawn = before.sizes[0].steps[1].value, after.sizes[0].steps[0].value
    assert drawn[0] > 5
    assert drawn[1] - drawn[0] < 20  # about 60 if it had gone on


async def test_a_second_tab_doesnt_bring_the_page_back_in_front(tab: ChromeTab, site: Path) -> None:
    """It is closed half a second after the click, when nobody looks at the page any more."""
    asked = page(
        site,
        "<body onclick=\"window.open('')\" style='height: 90vh'>"
        "<script>n = 0; (f = () => { n++; requestAnimationFrame(f); })()</script>",
    )
    before = await tab.check(asked, steps=steps({"run": "n"}))
    await tab.click(200, 200)
    await asyncio.sleep(2.5)
    after = await tab.check(None, steps=steps({"run": "n"}))
    assert after.notes == ["The page opened another, empty window, which was closed."]
    drawn = before.sizes[0].steps[0].value, after.sizes[0].steps[0].value
    assert drawn[1] - drawn[0] < 60  # about 120 if the page had come to the front


async def test_the_time_is_up_in_an_endless_script(tab: ChromeTab, site: Path) -> None:
    await tab.check(page(site, "x"))  # the start of the browser isn't part of the time below
    result = await tab.check(
        None, steps=steps({"run": "1"}, {"run": "while (true) {}"}, {"run": "2"}), timeout_s=1.5
    )
    assert not result.ok
    assert result.broke_off == "The time was up (1.5 s) while step 2 (run) at 1280x720."
    assert how(result) == [(True, ""), (False, "not finished"), (False, "not begun")]
    assert len(result.sizes[0].pictures) == 1
    again = await tab.check(None, steps=steps({"run": "document.title"}))
    assert texts(again) == ["Shop"]


async def test_a_page_that_reloads_for_ever_isnt_said_to_be_gone_on_with(
    tab: ChromeTab, site: Path
) -> None:
    await tab.check(page(site, "x"))  # the start of the browser isn't part of the time below
    result = await tab.check(page(site, "<script>location.reload()</script>"), timeout_s=3)
    assert result.broke_off.startswith("The time was up (3 s) while opening the page"), result
    assert not [note for note in result.notes if "gone on with" in note], result.notes


async def test_an_endless_script_in_a_frame_of_another_site_ends_too(
    tab: ChromeTab, site: Path, server: Server
) -> None:
    server.pages = {
        "/frame": "<script>onmessage = (e) => { while (e.data === 'go') {} "
        "e.source.postMessage('here', '*'); }</script>"
    }
    asked = page(site, f"<iframe id=f src=http://127.0.0.1:{server.port}/frame></iframe>")
    go = {"run": "f.contentWindow.postMessage('go', '*')"}
    assert (await tab.check(asked, steps=steps({"wait": 100}))).ok
    result = await tab.check(None, steps=steps(go, {"wait": "window.never"}), timeout_s=1.5)
    assert result.broke_off
    ping = (
        "new Promise((d) => { onmessage = (e) => d(e.data); f.contentWindow.postMessage(1, '*') })"
    )
    again = await tab.check(None, steps=steps({"run": ping}), timeout_s=5)
    assert texts(again) == ["here"]


async def test_a_step_to_a_page_that_doesnt_open_says_which_and_why(
    tab: ChromeTab, site: Path, server: Server
) -> None:
    server.close()  # nobody listens there any more
    asked = page(
        site,
        f"<a href=gone.html>Gone</a> <a href=http://127.0.0.1:{server.port}/x>Away</a>",
    )
    result = await tab.check(asked, steps=steps({"click": "Gone"}))
    address = result.address
    assert not result.ok
    assert unguessed(address) == "http://my-shop.tst-desk.localhost/gone.html"
    assert result.not_opened == (
        "The page went on to gone.html. The server answered 404 Not Found and sent no page."
    )
    assert [(e.kind, e.text) for e in result.errors] == [
        ("missing", "gone.html: there is no such file")
    ]
    again = await tab.check(None)
    assert again.address == address
    assert again.not_opened == (
        "The page of the last call had not opened (gone.html); nothing else was opened."
    )
    result = await tab.check(asked, steps=steps({"click": "Away"}))
    away = f"http://127.0.0.1:{server.port}/x"
    assert result.address == away
    assert result.not_opened == (
        f"The page went on to {away}. The page didn't open: nothing answers there. "
        "Is its server running? (net::ERR_CONNECTION_REFUSED)"
    )


async def test_a_page_higher_than_a_picture_says_what_is_missing(
    tab: ChromeTab, site: Path
) -> None:
    high = page(site, "<style>* { margin: 0 }</style><div style='height:20000px'>")
    result = await tab.check(high, steps=steps({"picture": "page"}))
    ((picture,),) = [seen.pictures for seen in result.sizes]
    assert _png_size(picture.png)[1] == 16_384
    assert picture.left_out == 20_000 - 16_384
    assert how(result)[0][1].startswith("the page is higher than Chrome can draw: 3616 pixels")


async def test_a_long_file_and_a_long_picture_come_whole(tab: ChromeTab, site: Path) -> None:
    (site / "long.bin").write_bytes(bytes(range(256)) * 12_000)  # 3 MB: several pieces
    noise = (
        "<style>*{margin:0}</style><canvas id=c width=1280 height=720></canvas><script>"
        "x = c.getContext('2d'); i = x.createImageData(1280, 720);"
        "for (k = 0; k < i.data.length; k++) i.data[k] = k % 4 === 3 ? 255 : Math.random() * 256;"
        "x.putImageData(i, 0, 0)</script>"
    )
    count = (
        "const b = new Uint8Array(await (await fetch('long.bin')).arrayBuffer());"
        "return [b.length, b.every((v, i) => v === i % 256)]"
    )
    result = await tab.check(page(site, noise), steps=steps({"run": count}, {"picture": True}))
    assert result.sizes[0].steps[0].value == [3_072_000, True]
    ((picture,),) = [seen.pictures for seen in result.sizes]
    assert len(picture.png) > 1_000_000
    assert picture.png.endswith(b"IEND\xaeB`\x82")


async def test_a_second_tab_is_really_closed(browser: ChromeBrowser, site: Path) -> None:
    tab = browser.tab("chat-1")
    page(site, "two", name="two.html")
    asked = page(site, "<a href=two.html target=_blank>Two</a>")
    await tab.check(asked, steps=steps({"click": "Two"}, {"wait": 100}))
    assert browser._run is not None
    ask = browser._run.pipe.ask
    async with asyncio.timeout(10):
        while True:
            open_now = (await ask("Target.getTargets"))["targetInfos"]
            if len([info for info in open_now if info["type"] == "page"]) == 2:
                break  # the page and its empty tab
            await asyncio.sleep(0.05)


async def test_what_a_wait_waited_for_is_told(tab: ChromeTab, site: Path) -> None:
    asked = page(site, "x")
    await tab.check(asked)  # the browser's start is not what is timed here
    result = await tab.check(None, steps=steps({"wait": "window.ready"}), timeout_s=1)
    assert result.broke_off == (
        "The time was up (1 s) while waiting for 'window.ready': nothing matches it as a "
        "selector and it isn't true as code."
    )


async def test_stop_in_an_endless_page(browser: ChromeBrowser, tab: ChromeTab, site: Path) -> None:
    looking = asyncio.create_task(tab.check(page(site, "<script>while (true) {}</script>")))
    other = browser.tab("chat-2")
    await other.check(page(site, "y", name="other.html"))
    began = time.monotonic()
    looking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await looking
    assert time.monotonic() - began < 1
    with pytest.raises(BrowserError, match="no page open"):
        await tab.check(None)
    # The other chat's page is untouched, and the browser is the same one.
    assert (await other.check(None, steps=steps({"run": "document.body.innerText"}))).ok


async def test_chats_have_cookies_of_their_own(browser: ChromeBrowser, site: Path) -> None:
    asked = page(site, "x")
    one, two = browser.tab("chat-1"), browser.tab("chat-2")
    await one.check(asked, steps=steps({"run": "document.cookie = 'who=one'; localStorage.a = 1"}))
    seen = await two.check(asked, steps=steps({"run": "document.cookie + localStorage.a"}))
    assert texts(seen) == ["undefined"]
    await one.close()
    seen = await one.check(asked, steps=steps({"run": "document.cookie"}))
    assert texts(seen) == [""]


async def test_a_browser_that_died_is_started_again(
    browser: ChromeBrowser, tab: ChromeTab, site: Path
) -> None:
    asked = page(site, "x")
    await tab.check(asked)
    assert browser._run is not None
    os.killpg(browser._run.pipe.pid, signal.SIGKILL)
    await until(lambda: browser._run is None or not browser._run.pipe.alive)
    with pytest.raises(BrowserError, match="had ended by itself"):
        await tab.check(None)
    os_pid = browser._run.pipe.pid if browser._run else None
    result = await tab.check(asked)
    assert result.ok
    assert browser._run is not None
    assert browser._run.pipe.pid != os_pid


async def test_a_page_that_crashes_is_told(tab: ChromeTab, site: Path) -> None:
    await tab.check(page(site, "x"))
    assert tab._page is not None
    asyncio.get_running_loop().call_later(0.3, tab._page.post, "Page.crash")
    began = time.monotonic()
    result = await tab.check(None, steps=steps({"wait": 5000}))
    assert time.monotonic() - began < 3
    assert not result.ok
    assert result.broke_off == "The page crashed."
    again = await tab.check(page(site, "x"))
    assert again.ok
    assert again.notes == ["The page crashed. A new one was started."]


async def test_the_last_tab_ends_the_browser(browser: ChromeBrowser, site: Path) -> None:
    asked = page(site, "x")
    one, two = browser.tab("chat-1"), browser.tab("chat-2")
    await one.check(asked)
    await two.check(asked)
    assert browser._run is not None
    pid = browser._run.pipe.pid
    await one.close()
    assert browser._run is not None
    await two.close()
    assert browser._run is None
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    data = browser._data_dir
    assert list((data / "browser-run").iterdir()) == []


async def test_the_older_tools_work_on_the_same_page(tab: ChromeTab, site: Path) -> None:
    page(site, "<h1>Two</h1>", name="two.html")
    asked = page(site, "<h1>One</h1><a href=two.html>On</a><input id=q autofocus>")
    where = await tab.navigate(Path(asked).as_uri())
    assert (where["title"], where["loading"]) == ("Shop", False)
    read = await tab.read_page()
    assert "One" in read.text
    assert [element.name for element in read.elements if element.tag == "a"] == ["On"]
    await tab.keys(text="héllo", key="Enter")
    seen = await tab.check(None, steps=steps({"run": "q.value"}))
    assert texts(seen) == ["héllo"]
    await tab.navigate(where["url"].replace("index.html", "two.html"))
    assert (await tab.go("back"))["url"].endswith("/index.html")
    with pytest.raises(BrowserError, match="no page to go back"):
        await tab.go("back")
        await tab.go("back")
        await tab.go("back")
    assert (await tab.screenshot_png()).startswith(b"\x89PNG")
    with pytest.raises(BrowserError, match="Nothing matched"):
        await tab.wait(200, "#never")
    hit = await tab.hit_test(20, 40)
    assert hit["xpath"] and hit["box"]["width"] > 0


@pytest.mark.skipif(sys.platform == "win32", reason="kill -9 is a word of Linux and macOS")
async def test_nothing_is_left_when_the_engine_is_killed(tmp_path: Path, site: Path) -> None:
    asked = page(site, "<script>while (true) {}</script>")
    code = textwrap.dedent(f"""
        import asyncio, sys
        from pathlib import Path
        import tstd.browser.chrome as chrome
        chrome.ways_to_draw = lambda: ("software",)
        async def main():
            browser = chrome.ChromeBrowser(Path({str(tmp_path / "data")!r}))
            looking = asyncio.create_task(browser.tab("a").check({asked!r}))
            while browser._run is None:
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.5)
            print(browser._run.pipe.pid, flush=True)
            await looking
        asyncio.run(main())
    """)
    engine = await asyncio.create_subprocess_exec(
        sys.executable, "-c", code, stdout=subprocess.PIPE
    )
    assert engine.stdout is not None
    pid = int(await engine.stdout.readline())
    os.kill(pid, 0)
    engine.kill()
    await engine.wait()

    def gone() -> bool:
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return True
        return False

    await until(gone)
    left = tmp_path / "data" / "browser-run"
    assert list(left.iterdir())
    fresh = ChromeBrowser(tmp_path / "data")
    await until(lambda: not list(left.iterdir()))
    await fresh.aclose()


async def test_values_come_back_readable(tab: ChromeTab, site: Path) -> None:
    asked = page(site, "<b id=x class='a b'></b><i></i>")
    result = await tab.check(
        asked,
        steps=steps(
            {"run": "x.getBoundingClientRect().height"},
            {"run": "new DOMRect(1, 2, 3, 4).toJSON().width"},
            {"run": "({ rect: new DOMRect(1, 2, 3, 4) })"},
            {"run": "document.querySelectorAll('b, i')"},
            {"run": "x"},
            {"run": "new Map([['a', 1n]])"},
            {"run": "new Date(0)"},
            {"run": "window"},
            {"run": "return [undefined, NaN, 'é']"},
            {"run": "const twice = 1"},
            {"run": "const twice = 2; twice"},
            {"run": "() => 5"},
            {"run": "async () => { await null; return { a: 1 }; }"},
            {"run": "nothing.here"},
        ),
    )
    said = [(step.text or step.message) for step in result.sizes[0].steps]
    assert said[1:] == [
        "3",
        '{"rect":{"x":1,"y":2,"width":3,"height":4,"top":2,"right":4,"bottom":6,"left":1}}',
        '["<b#x.a.b>","<i>"]',
        '"<b#x.a.b>"',
        '[["a","1"]]',
        '"1970-01-01T00:00:00.000Z"',
        "Window",
        '[null,null,"é"]',
        "undefined",
        "2",
        "5",
        '{"a":1}',
        "ReferenceError: nothing is not defined",
    ]
    assert result.errors == []


async def test_code_that_sends_the_page_elsewhere_is_waited_for(tab: ChromeTab, site: Path) -> None:
    page(site, "Two", name="two.html")
    result = await tab.check(
        page(site, "<a href=two.html>On</a>"),
        steps=steps(
            {"run": "location.href = 'two.html'"},
            {"run": "document.body.innerText"},
            {"run": "history.back()"},
            {"click": "On"},
            {"run": "document.body.innerText"},
            {"run": "location.reload()"},
            {"expect": "document.body.innerText === 'Two'"},
        ),
    )
    assert result.ok, how(result)
    assert [step.text for step in result.sizes[0].steps][1::3] == ["Two", "Two"]
    assert result.address.endswith("/two.html")


async def test_a_page_in_an_endless_script_is_opened_again_after_a_repair(
    tab: ChromeTab, site: Path
) -> None:
    asked = page(site, "<script>onvisibilitychange = () => { while (true) {} }</script>")
    assert (await tab.check(asked)).ok  # it begins once nobody looks any more
    await asyncio.sleep(0.3)
    result = await tab.check(page(site, "mended"), timeout_s=15)
    assert result.ok, result


async def test_code_that_fails_runs_only_once(tab: ChromeTab, site: Path) -> None:
    code = "{ a: (window.times = (window.times || 0) + 1, JSON.parse('x')) }"
    result = await tab.check(page(site, "x"), steps=steps({"run": code}))
    assert "SyntaxError" in how(result)[0][1]
    assert texts(await tab.check(None, steps=steps({"run": "window.times"}))) == ["1"]


# -- the tool ----------------------------------------------------------------


async def test_the_tool_tells_what_is_wrong_with_a_page_and_shows_it(
    browser: ChromeBrowser, tmp_path: Path
) -> None:
    from tests.test_browser_check_tool import Desk

    desk = Desk(tmp_path, browser)
    folder = desk.root / "site"
    (folder / ".env").write_text("KEY=1")
    page(
        folder,
        "<h1>Total: 10</h1><button onclick=\"document.querySelector('h1').textContent = "
        "'Total: 12'\">Add</button><div style='width: 600px'>wide</div>"
        "<script>fetch('.env'); console.error('no prices')</script>",
    )
    twelve = {"expect": "document.querySelector('h1').textContent === 'Total: 12'"}
    result = await desk.check(open="site/index.html", sizes=["1280x720", "390x844"], steps=[twelve])
    assert (result.status, result.check_code) == ("success", 1)
    lines = result.output.splitlines()
    assert lines[0].startswith("NOT TRUE at 1280x720: 1 expect")
    assert any("TOO WIDE" in line and "390x844" in line for line in lines)
    assert "no prices" in result.output and '".env"' in result.output
    assert len(result.images) == 2
    # Mended by a click, as a person would.
    clicked = await desk.check(steps=[{"click": "Add"}, twelve, {"picture": "window"}])
    assert clicked.check_code == 0 and len(clicked.images) == 1
    # The older tools act on the same page.
    assert "Total: 12" in (await desk.call("browser_read")).output


async def test_the_page_from_outside_the_workspace_reads_what_the_question_named(
    browser: ChromeBrowser, tmp_path: Path
) -> None:
    from tests.test_browser_check_tool import Desk

    desk = Desk(tmp_path, browser)
    notes = tmp_path / "notes"
    (notes / "list.txt").write_text("milk")
    (tmp_path / "other.txt").write_text("not yours")
    get = "fetch('{}').then((r) => r.ok ? r.text() : r.status)"
    result = await desk.check(
        open=str(notes / "plan.html"),
        steps=[{"run": get.format("list.txt")}, {"run": get.format("../other.txt")}],
    )
    assert len(desk.asked.cards) == 1
    assert "1 run " in result.output and "milk" in result.output
    assert "not yours" not in result.output


def test_the_packed_engine_tries_its_browser_on_a_page(tmp_path: Path) -> None:
    """``tstd --page-check``, as the packaging job calls it on each system."""
    entry = Path(__file__).parents[1] / "scripts" / "tstd_sidecar_entry.py"
    code = (
        f"import runpy, sys; sys.path[:0] = {[p for p in sys.path if p]!r}; "
        "import tstd.browser.chrome as chrome; chrome.ways_to_draw = lambda: ('software',); "
        f"runpy.run_path({str(entry)!r}, run_name='__main__')"
    )
    argv = [sys.executable, "-c", code, "--page-check", str(tmp_path)]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False)
    seen = json.loads((tmp_path / "page-check.json").read_text())
    assert (done.returncode, seen["good"], seen["errors"]) == (0, True, []), (seen, done.stderr)
    assert not list((tmp_path / "data" / "browser-run").glob("*"))
