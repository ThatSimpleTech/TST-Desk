"""Read aloud (TD-5509): the voice's download, its helper process, and the wire."""

# The symbols below are phonetic spelling, not mistyped letters.
# ruff: noqa: RUF001

from __future__ import annotations

import array
import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import sys
import threading
import wave
import zipfile
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import connect

from tstd import config as config_module
from tstd import read_aloud, read_aloud_engine
from tstd.config import ReadAloudConfig, load_config
from tstd.daemon import Daemon
from tstd.managed_policy import parse_policy
from tstd.protocol import PROTOCOL_VERSION, ReadAloudInfo
from tstd.read_aloud import ReadAloud, ReadAloudError, _File, _Kit

# A stand-in for the voice's process: it answers with the text it was given.
HELPER = """
import base64, json, os, sys, time
print(json.dumps({"ok": True}), flush=True)
for line in sys.stdin:
    text = json.loads(line)["text"]
    if text == "crash": os._exit(3)
    if text == "bad": print(json.dumps({"ok": False, "error": "no"}), flush=True); continue
    if text.startswith("slow"): time.sleep(0.3)
    said = f"{os.getpid()} {text}".encode()
    print(json.dumps({"ok": True, "audio_b64": base64.b64encode(said).decode()}), flush=True)
"""


def _wheel(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


FILES = {
    "model.bin": b"m" * 300_000,
    "voice.bin": b"v" * 1_000,
    "tokens.json": b"{}",
    "pkg/runtime.whl": _wheel({"onnxruntime/capi/run.so": b"run", "onnxruntime/other.py": b""}),
    "pkg/speller.whl": _wheel(
        {
            "espeakng_loader/spell.so": b"spell",
            "espeakng_loader/espeak-ng-data/en_dict": b"en",
            "espeakng_loader/espeak-ng-data/ru_dict": b"ru",
            "espeakng_loader/espeak-ng-data/lang/gmw/en-US": b"us",
        }
    ),
}


def _pin(name: str, path: str, *, packaged: bool = False) -> _File:
    data = FILES[f"pkg/{path}" if packaged else path]
    return _File(name, path, len(data), hashlib.sha256(data).hexdigest(), packaged)


def _kit() -> _Kit:
    kit = _Kit(
        _pin("model.onnx", "model.bin"),
        _pin("runtime.whl", "runtime.whl", packaged=True),
        "run.so",
        _pin("speller.whl", "speller.whl", packaged=True),
        "spell.so",
    )
    return kit


class _Source:
    """The download server: what it holds, and what it was asked for."""

    def __init__(self) -> None:
        self.files = dict(FILES)
        self.asked: list[tuple[str, str | None]] = []
        self.url = ""

    def config(self) -> ReadAloudConfig:
        return ReadAloudConfig(model_url=self.url, packages_url=f"{self.url}/pkg/")


@pytest.fixture
def source(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Source]:
    monkeypatch.setattr(read_aloud, "_VOICE", _pin("voice.bin", "voice.bin"))
    monkeypatch.setattr(read_aloud, "_TOKENS", _pin("tokenizer.json", "tokens.json"))
    held = _Source()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = self.path.lstrip("/")
            wanted = self.headers.get("Range")
            held.asked.append((path, wanted))
            if path not in held.files:
                self.send_error(404)
                return
            data = held.files[path]
            start = int(wanted.removeprefix("bytes=").rstrip("-")) if wanted else 0
            self.send_response(206 if wanted else 200)
            self.send_header("Content-Length", str(len(data) - start))
            self.end_headers()
            self.wfile.write(data[start:])

        def log_message(self, *args: object) -> None: ...

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    held.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    yield held
    server.shutdown()
    server.server_close()
    thread.join()


def _put(path: Path, data: bytes) -> None:
    path.parent.mkdir()
    path.write_bytes(data)


def _held(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in folder.rglob("*")
        if p.is_file() and p.name != "installed.json"
    }


class _Heard:
    def __init__(self) -> None:
        self.states: list[ReadAloudInfo] = []

    async def __call__(self, state: ReadAloudInfo) -> None:
        self.states.append(state)


async def _install(voice: ReadAloud) -> ReadAloudInfo:
    voice.install()
    if voice._download is not None:
        await voice._download
    return voice.info()


@contextlib.asynccontextmanager
async def _ready(tmp_path: Path) -> AsyncIterator[ReadAloud]:
    """A voice already on disk, spoken by the stand-in helper."""
    script = tmp_path / "helper.py"
    script.write_text(HELPER, encoding="utf-8")
    kit = _kit()
    voice = ReadAloud(
        tmp_path,
        ReadAloudConfig,
        _Heard(),
        kit=kit,
        command=lambda _folder: [sys.executable, "-I", str(script)],
    )
    voice.folder.mkdir()
    (voice.folder / "installed.json").write_text(json.dumps({"pin": kit.pin}), encoding="utf-8")
    try:
        yield voice
    finally:
        await voice.aclose()


class TestDownload:
    async def test_fetches_checks_and_unpacks(self, tmp_path: Path, source: _Source) -> None:
        heard = _Heard()
        voice = ReadAloud(tmp_path, source.config, heard, kit=_kit())
        offer = voice.info()
        assert offer.status == "absent"
        assert offer.total_bytes == sum(len(data) for data in FILES.values())
        assert source.asked == [], "nothing is fetched until someone asks"

        assert (await _install(voice)).status == "ready"

        assert _held(voice.folder) == {
            "model.onnx": FILES["model.bin"],
            "voice.bin": FILES["voice.bin"],
            "tokenizer.json": FILES["tokens.json"],
            "run.so": b"run",
            "spell.so": b"spell",
            "espeak-ng-data/en_dict": b"en",
            "espeak-ng-data/lang/gmw/en-US": b"us",
        }
        assert os.listdir(tmp_path) == ["read-aloud"], "no leftovers"
        assert heard.states[-1].status == "ready"
        told = [s.received_bytes for s in heard.states[:-1]]
        assert told == sorted(told) and told[-1] == offer.total_bytes

    async def test_unpacks_what_windows_may_lack(self, tmp_path: Path, source: _Source) -> None:
        """Both libraries need Microsoft's C++ runtime, which Windows comes without."""
        names = ("msvcp140.dll", "msvcp140_1.dll", "vcruntime140.dll", "concrt140.dll")
        inside = {f"ms-1.data/data/{n}": b"other" for n in names}
        inside |= {f"ms-1.data/data/Scripts/{n}": n.encode() for n in names}
        source.files["pkg/system.whl"] = data = _wheel(inside)
        system = _File(
            "system.whl", "system.whl", len(data), hashlib.sha256(data).hexdigest(), True
        )
        voice = ReadAloud(tmp_path, source.config, _Heard(), kit=replace(_kit(), system=system))
        await _install(voice)
        files = _held(voice.folder)
        assert {n: b for n, b in files.items() if n.endswith(".dll")} == {
            n: n.encode() for n in names[:3]
        }
        assert not [n for n in files if n.endswith(".whl")]

    async def test_carries_on_where_it_stopped(self, tmp_path: Path, source: _Source) -> None:
        _put(tmp_path / "read-aloud.part" / "model.onnx", FILES["model.bin"][:200_000])
        voice = ReadAloud(tmp_path, source.config, _Heard(), kit=_kit())

        assert (await _install(voice)).status == "ready"

        assert ("model.bin", "bytes=200000-") in source.asked
        assert _held(voice.folder)["model.onnx"] == FILES["model.bin"]

    async def test_a_damaged_file_is_refused(self, tmp_path: Path, source: _Source) -> None:
        source.files["model.bin"] = b"x" * len(FILES["model.bin"])
        voice = ReadAloud(tmp_path, source.config, _Heard(), kit=_kit())

        state = await _install(voice)

        assert state.status == "absent" and "damaged" in state.detail
        assert not voice.folder.exists()
        source.files["model.bin"] = FILES["model.bin"]
        assert (await _install(voice)).status == "ready", "trying again works"

    async def test_a_file_that_runs_on_is_not_written_out(
        self, tmp_path: Path, source: _Source
    ) -> None:
        """A sign-in page or a broken server can send far more than was asked for."""
        source.files["model.bin"] = FILES["model.bin"] + b"x" * 20_000_000
        heard = _Heard()
        voice = ReadAloud(tmp_path, source.config, heard, kit=_kit())

        state = await _install(voice)

        assert state.status == "absent" and "damaged" in state.detail
        assert all(told.received_bytes <= told.total_bytes for told in heard.states)
        assert "model.onnx" not in os.listdir(tmp_path / "read-aloud.part")

    async def test_a_failed_download_says_so(self, tmp_path: Path, source: _Source) -> None:
        del source.files["model.bin"]
        voice = ReadAloud(tmp_path, source.config, _Heard(), kit=_kit())
        state = await _install(voice)
        assert state.status == "absent" and "404" in state.detail
        assert source.url not in state.detail

    async def test_another_pin_is_another_voice(self, tmp_path: Path, source: _Source) -> None:
        voice = ReadAloud(tmp_path, source.config, _Heard(), kit=_kit())
        await _install(voice)
        newer = replace(_kit(), model=replace(_kit().model, sha256="0" * 64))
        assert ReadAloud(tmp_path, source.config, _Heard(), kit=newer).info().status == "absent"

    def test_no_address_means_no_offer(self, tmp_path: Path) -> None:
        voice = ReadAloud(tmp_path, ReadAloudConfig, _Heard(), kit=_kit())
        assert voice.info().status == "unavailable"
        voice.install()
        assert voice._download is None


class TestKits:
    def test_every_platform_the_app_ships_for_has_one(self) -> None:
        shipped = {"linux-x86_64", "linux-aarch64", "win-amd64", "darwin-arm64", "darwin-x86_64"}
        assert shipped <= read_aloud._KITS.keys()

    @pytest.mark.parametrize(
        ("release", "machine", "kit"),
        [
            ("15.1", "arm64", "darwin-arm64"),
            ("13.6", "arm64", "darwin-arm64-13"),
            ("15.1", "x86_64", "darwin-x86_64"),
        ],
    )
    def test_a_mac_takes_the_one_it_can_load(
        self, monkeypatch: pytest.MonkeyPatch, release: str, machine: str, kit: str
    ) -> None:
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr("platform.machine", lambda: machine)
        monkeypatch.setattr("platform.mac_ver", lambda: (release, ("", "", ""), machine))
        assert read_aloud.kit_name() == kit

    def test_the_shipped_addresses_are_set(self) -> None:
        shipped = load_config().read_aloud
        assert shipped.model_url.startswith("https://")
        assert shipped.packages_url.startswith("https://")

    def test_a_company_that_does_not_allow_the_host_turns_it_off(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = "allow:\n  model_hosts: [models.example.com]\n"
        monkeypatch.setattr(
            config_module, "read_policy", lambda: parse_policy(text, tmp_path / "p.yaml")
        )
        config = load_config()
        assert config.read_aloud == ReadAloudConfig()
        voice = ReadAloud(tmp_path, lambda: config.read_aloud, _Heard(), kit=_kit())
        assert voice.info().status == "unavailable"


class TestSpeaking:
    async def test_in_the_order_asked_by_one_helper(self, tmp_path: Path) -> None:
        async with _ready(tmp_path) as voice:
            said = await asyncio.gather(*(voice.say(t) for t in ("slow one", "two", "three")))
            pids, texts = zip(*(s.decode().split(" ", 1) for s in said), strict=True)
            assert texts == ("slow one", "two", "three")
            assert len(set(pids)) == 1

    async def test_stop_drops_what_was_not_answered(self, tmp_path: Path) -> None:
        async with _ready(tmp_path) as voice:
            got: list[str] = []

            async def answer(wav: bytes, problem: str) -> None:
                got.append(problem or wav.decode().split(" ", 1)[1])

            for text in ("slow a", "slow b", "slow c"):
                voice.ask("window", text, answer)
            await asyncio.sleep(0.05)
            voice.stop("window")
            # Another window's sentence gets its own answer, not a dropped one's.
            assert (await voice.say("other")).endswith(b" other")
            assert got == []

    async def test_a_crash_is_reported_and_recovered(self, tmp_path: Path) -> None:
        async with _ready(tmp_path) as voice:
            with pytest.raises(ReadAloudError, match="stopped unexpectedly"):
                await voice.say("crash")
            assert (await voice.say("again")).endswith(b" again")

    async def test_one_bad_sentence_does_not_end_the_helper(self, tmp_path: Path) -> None:
        async with _ready(tmp_path) as voice:
            before = (await voice.say("a")).split()[0]
            with pytest.raises(ReadAloudError, match="could not read that"):
                await voice.say("bad")
            assert (await voice.say("b")).split()[0] == before

    async def test_a_quiet_helper_ends_and_comes_back(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(read_aloud, "_QUIET_SECONDS", 0.05)
        async with _ready(tmp_path) as voice:
            before = (await voice.say("a")).split()[0]
            helper = voice._helper
            assert helper is not None
            await asyncio.wait_for(helper.wait(), 5)
            assert (await voice.say("b")).split()[0] != before

    async def test_stopping_reaches_a_helper_inside_a_helper(self, tmp_path: Path) -> None:
        """The packaged engine is one: its outer process unpacks and starts the inner."""
        async with _ready(tmp_path) as voice:
            inner = voice._command(voice.folder)
            outer = "import subprocess, sys; sys.exit(subprocess.call(sys.argv[1:]))"
            voice._command = lambda _folder: [sys.executable, "-I", "-c", outer, *inner]
            assert (await voice.say("a")).endswith(b" a")
            helper = voice._helper
            assert helper is not None
            await asyncio.wait_for(voice.aclose(), 10)
            assert helper.returncode == 0

    async def test_nothing_is_said_without_the_voice(self, tmp_path: Path) -> None:
        voice = ReadAloud(tmp_path, ReadAloudConfig, _Heard(), kit=_kit())
        with pytest.raises(ReadAloudError, match="not downloaded"):
            await voice.say("hello")


class TestEngineText:
    """What needs no model: how text is cut, spelled and wrapped."""

    def test_marks_inside_numbers_are_not_pauses(self) -> None:
        text = "Version 0.5.18 ran 13,033 tests: all passed! So, done"
        assert list(read_aloud_engine.clauses(text)) == [
            ("Version 0.5.18 ran 13,033 tests", ":"),
            ("all passed", "!"),
            ("So", ","),
            ("done", ""),
        ]

    def test_a_short_form_is_not_the_end_of_a_sentence(self) -> None:
        text = "Ask Dr. Smith, e.g. on Main St. today. Then stop."
        assert list(read_aloud_engine.clauses(text)) == [
            ("Ask Dr. Smith", ","),
            ("e.g. on Main St. today", "."),
            ("Then stop", "."),
        ]

    def test_a_dash_between_words_is_a_pause(self) -> None:
        assert list(read_aloud_engine.clauses("one - two — three")) == [
            ("one", "—"),
            ("two", "—"),
            ("three", ""),
        ]

    @pytest.mark.parametrize(
        ("espeak", "kokoro"),
        [
            ("t^ʃˈe^ɪnd^ʒ", "ʧˈAnʤ"),
            ("sˌo^ʊ", "sˌO"),
            ("wˈɜːk", "wˈɜɹk"),
            ("bˈʌtn\u0329", "bˈʌtᵊn"),
            ("wˈɔːɾɚ", "wˈɔTəɹ"),
        ],
    )
    def test_sounds_are_kokoros_own(self, espeak: str, kokoro: str) -> None:
        assert read_aloud_engine.to_kokoro(espeak) == kokoro

    def test_long_text_is_cut_at_a_space(self) -> None:
        parts = list(read_aloud_engine.pieces("abc def ghi", limit=8))
        assert parts == ["abc def", "ghi"]
        assert list(read_aloud_engine.pieces("a" * 20, limit=8)) == ["a" * 8, "a" * 8, "a" * 4]

    def test_the_wav_is_plain_and_never_wraps_around(self) -> None:
        data = read_aloud_engine.to_wav(array.array("f", [0.0, 1.0, -1.0, 2.0]))
        with wave.open(io.BytesIO(data)) as wav:
            assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 24_000)
            samples = array.array("h", wav.readframes(4))
        assert samples.tolist() == [0, 32_767, -32_767, 32_767]

    def test_it_ends_when_its_input_closes_even_in_mid_sentence(self) -> None:
        import subprocess

        slow = (
            "import pathlib, time, tstd.read_aloud_engine as e\n"
            "class Voice:\n"
            "    def __init__(self, folder): pass\n"
            "    def say(self, text): time.sleep(60)\n"
            "e.Voice = Voice\n"
            "e.serve(pathlib.Path())"
        )
        with subprocess.Popen(
            [sys.executable, "-c", slow], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        ) as engine:
            assert engine.stdin is not None
            assert engine.stdout is not None
            assert json.loads(engine.stdout.readline()) == {"ok": True}
            engine.stdin.write(b'{"text": "a long one"}\n')
            engine.stdin.close()
            assert engine.wait(10) == 0

    def test_a_folder_with_no_voice_is_an_answer_not_a_traceback(self, tmp_path: Path) -> None:
        import subprocess

        ran = subprocess.run(
            [sys.executable, "-m", "tstd.read_aloud_engine", str(tmp_path)],
            input=b"",
            capture_output=True,
            timeout=30,
            check=False,
        )
        assert ran.returncode == 1
        assert json.loads(ran.stdout)["ok"] is False
        assert b"Traceback" not in ran.stderr


async def _until(ws: Any, kind: str) -> dict[str, Any]:
    while True:
        frame = json.loads(await asyncio.wait_for(ws.recv(), 10))
        if frame["type"] == kind:
            return dict(frame)


async def test_over_the_wire(tmp_path: Path) -> None:
    """A window asks, hears back on its own connection, and stays free meanwhile."""
    async with _ready(tmp_path) as voice:
        daemon = Daemon(data_dir=tmp_path / "data")
        voice._announce = daemon._tell_read_aloud
        daemon.read_aloud = voice
        run = asyncio.create_task(daemon.run())
        try:
            for _ in range(250):
                if daemon.ws_server.port:
                    break
                await asyncio.sleep(0.02)
            async with connect(f"ws://127.0.0.1:{daemon.ws_server.port}") as ws:
                token = daemon.ws_server.token
                hello = {"type": "hello", "token": token, "version": PROTOCOL_VERSION}
                await ws.send(json.dumps(hello))
                await _until(ws, "hello_ack")
                await ws.send(json.dumps({"type": "read_aloud", "id": "7", "text": "slow hi"}))
                await ws.send(json.dumps({"type": "get_setup_state"}))
                first = json.loads(await asyncio.wait_for(ws.recv(), 10))
                while first["type"] not in ("setup_state", "read_aloud_audio"):
                    first = json.loads(await asyncio.wait_for(ws.recv(), 10))
                assert first["type"] == "setup_state", "the sentence did not hold the line"
                assert first["read_aloud"]["status"] == "ready"
                audio = await _until(ws, "read_aloud_audio")
                assert audio["id"] == "7" and audio["ok"] is True
                assert base64.b64decode(audio["audio_b64"]).endswith(b" slow hi")

                await ws.send(json.dumps({"type": "read_aloud", "id": "8", "text": "crash"}))
                failed = await _until(ws, "read_aloud_audio")
                assert failed["ok"] is False and "stopped" in failed["detail"]

                await ws.send(json.dumps({"type": "install_read_aloud"}))
                assert (await _until(ws, "read_aloud_state"))["read_aloud"]["status"] == "ready"
        finally:
            run.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await run
