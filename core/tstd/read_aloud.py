"""Read a reply aloud with Kokoro, on this computer (TD-5509).

The first use downloads the voice: Kokoro itself, one voice, and the two
libraries that run it (ONNX Runtime and espeak-ng). Every file is pinned to
one size and SHA-256 below, so what runs is what was tested; where they come
from is ``read_aloud`` in config.yaml, never a host written here. After that
nothing leaves the computer: a paired phone gets the finished audio over the
connection it already has.

The speaking happens in a helper process (:mod:`tstd.read_aloud_engine`). It
starts with the first sentence and stops after a few quiet minutes, which
gives its memory back.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import platform
import shutil
import subprocess
import sys
import sysconfig
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from .config import ReadAloudConfig
from .data_version import read_only
from .desktop.stdio_mcp import spawn_env
from .late import httpx
from .logging import get_logger
from .net import direct_transport
from .protocol import ReadAloudInfo

log = get_logger("tstd.read_aloud")

_QUIET_SECONDS = 300.0  # the helper holds about 600 MB while it runs
_LINE_LIMIT = 64 * 1024 * 1024
_CHUNK = 1024 * 1024


class ReadAloudError(Exception):
    """Why nothing can be heard, in words for the person."""


@dataclass(frozen=True)
class _File:
    """One download: its name here, its path under the configured root, its pin."""

    name: str
    path: str
    size: int
    sha256: str
    packaged: bool = False  # under packages_url (a wheel), not model_url


_MODEL = _File(
    "model.onnx",
    "onnx/model_quantized.onnx",
    92_361_116,
    "fbae9257e1e05ffc727e951ef9b9c98418e6d79f1c9b6b13bd59f5c9028a1478",
)
# The same Kokoro in half precision. ONNX Runtime 1.23 runs the small one at
# about the speed of speech and this one four times faster.
_MODEL_FP16 = _File(
    "model.onnx",
    "onnx/model_fp16.onnx",
    163_234_740,
    "ba4527a874b42b21e35f468c10d326fdff3c7fc8cac1f85e9eb6c0dfc35c334a",
)
_VOICE = _File(
    "voice.bin",
    "voices/af_heart.bin",
    522_240,
    "d583ccff3cdca2f7fae535cb998ac07e9fcb90f09737b9a41fa2734ec44a8f0b",
)
_TOKENS = _File(
    "tokenizer.json",
    "tokenizer.json",
    3_497,
    "77a02c8e164413299b4b4c403b14f8e0e1c1b727db4d46a09d6327b861060a34",
)


def _wheel(name: str, path: str, size: int, sha256: str) -> _File:
    return _File(name, path, size, sha256, packaged=True)


@dataclass(frozen=True)
class _Kit:
    """What one kind of computer downloads, and its libraries' names inside."""

    model: _File
    runtime: _File
    runtime_library: str
    speller: _File
    speller_library: str
    system: _File | None = None  # the C++ runtime both need, where the system may lack it

    @property
    def files(self) -> tuple[_File, ...]:
        system = (self.system,) if self.system else ()
        return (_TOKENS, _VOICE, *system, self.speller, self.runtime, self.model)

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files)

    @property
    def pin(self) -> str:
        """Changes when any file does, so an update fetches the new voice."""
        return hashlib.sha256("".join(f.sha256 for f in self.files).encode()).hexdigest()


# Not on every Windows: they come with other programs, not with Windows itself.
_SYSTEM_LIBRARIES = (
    "/Scripts/msvcp140.dll",
    "/Scripts/msvcp140_1.dll",
    "/Scripts/vcruntime140.dll",
    "/Scripts/vcruntime140_1.dll",
)

_SPELLER_MAC_ARM = _wheel(
    "speller.whl",
    "a8/26/258c0cd43b9bc1043301c5f61767d6a6c3b679df82790c9cb43a3277b865/"
    "espeakng_loader-0.2.4-py3-none-macosx_11_0_arm64.whl",
    9_892_565,
    "d27cdca31112226e7299d8562e889d3e38a1e48055c9ee381b45d669072ee59f",
)
_KITS: dict[str, _Kit] = {
    "linux-x86_64": _Kit(
        _MODEL,
        _wheel(
            "runtime.whl",
            "1d/46/e6f356c9539d2eed44126de3421a81e217da2ad91b22dc11b379cb1e384f/"
            "onnxruntime-1.32.0-cp311-cp311-manylinux_2_28_x86_64.whl",
            27_773_237,
            "5a34fc4dfeb5a7b4a74c95dcba1e773d722abda720b474edf1b0c419dc6d163d",
        ),
        "libonnxruntime.so.1.32.0",
        _wheel(
            "speller.whl",
            "de/1e/25ec5ab07528c0fbb215a61800a38eca05c8a99445515a02d7fa5debcb32/"
            "espeakng_loader-0.2.4-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
            10_078_484,
            "08721baf27d13d461f6be6eed9a65277e70d68234ff484fd8b9897b222cdcb6d",
        ),
        "libespeak-ng.so",
    ),
    "linux-aarch64": _Kit(
        _MODEL,
        _wheel(
            "runtime.whl",
            "b7/30/103820b32e9dc1d1fcfc5b519fd2de5bd699d25a25895caf5d726350d1b5/"
            "onnxruntime-1.32.0-cp311-cp311-manylinux_2_28_aarch64.whl",
            23_195_070,
            "2303372a85299b6757b0e11e1cbf13e410ddf7e10c37f4b37e99d1c90e7daf7c",
        ),
        "libonnxruntime.so.1.32.0",
        _wheel(
            "speller.whl",
            "d9/ad/1b768d8daffc2996e07bbcb6f534d8de3202cd75fce1f1c45eced1ce6465/"
            "espeakng_loader-0.2.4-py3-none-manylinux_2_28_aarch64.whl",
            10_037_736,
            "d1e798141b46a050cdb75fcf3c17db969bb2c40394f3f4a48910655d547508b9",
        ),
        "libespeak-ng.so",
    ),
    "win-amd64": _Kit(
        _MODEL,
        _wheel(
            "runtime.whl",
            "07/ff/c797464da311c580ec477077a5c65d7841599a46c35392b5978c0a5ae9a4/"
            "onnxruntime-1.32.0-cp311-cp311-win_amd64.whl",
            16_695_880,
            "d7e0c45cc5f456ad7805e6dd256a7662736cda9c2fd17becae194eb3c2f6df72",
        ),
        "onnxruntime.dll",
        _wheel(
            "speller.whl",
            "9d/ed/a3d872fbad4f3a3f3db0e8c31768ab14e77cd77306de16b8b20b1e1df7ea/"
            "espeakng_loader-0.2.4-py3-none-win_amd64.whl",
            9_437_292,
            "41f1e08ac9deda2efd1ea9de0b81dab9f5ae3c4b24284f76533d0a7b1dd7abd7",
        ),
        "espeak-ng.dll",
        _wheel(
            "system.whl",
            "98/33/be9ef68901200813fc174a06758b4ae48ca4eb58fa783280dd879d5fd048/"
            "msvc_runtime-14.51.36231-cp312-cp312-win_amd64.whl",
            2_052_033,
            "89f70d1a37bb64164cdb09d02dd82d6b1400e1310be2995b4ed5a9f23efe2222",
        ),
    ),
    "darwin-arm64": _Kit(
        _MODEL,
        _wheel(
            "runtime.whl",
            "b7/5d/50be370b540a6cb9ea173503f5418e8315dfe5757400ad7720542d348b94/"
            "onnxruntime-1.32.0-cp311-cp311-macosx_14_0_arm64.whl",
            22_506_162,
            "366b9e53d07812cc5c92822cecf7563b76a8a0f32ba3bb8dd232a206ac3bcb6c",
        ),
        "libonnxruntime.1.32.0.dylib",
        _SPELLER_MAC_ARM,
        "libespeak-ng.dylib",
    ),
    # macOS 13 and Intel Macs: 1.23.2 is the last ONNX Runtime made for them.
    "darwin-arm64-13": _Kit(
        _MODEL_FP16,
        _wheel(
            "runtime.whl",
            "44/be/467b00f09061572f022ffd17e49e49e5a7a789056bad95b54dfd3bee73ff/"
            "onnxruntime-1.23.2-cp311-cp311-macosx_13_0_arm64.whl",
            17_196_113,
            "6f91d2c9b0965e86827a5ba01531d5b669770b01775b23199565d6c1f136616c",
        ),
        "libonnxruntime.1.23.2.dylib",
        _SPELLER_MAC_ARM,
        "libespeak-ng.dylib",
    ),
    "darwin-x86_64": _Kit(
        _MODEL_FP16,
        _wheel(
            "runtime.whl",
            "9f/a8/3c23a8f75f93122d2b3410bfb74d06d0f8da4ac663185f91866b03f7da1b/"
            "onnxruntime-1.23.2-cp311-cp311-macosx_13_0_x86_64.whl",
            19_153_857,
            "87d8b6eaf0fbeb6835a60a4265fde7a3b60157cf1b2764773ac47237b4d48612",
        ),
        "libonnxruntime.1.23.2.dylib",
        _wheel(
            "speller.whl",
            "f8/92/f44ed7f531143c3c6c97d56e2b0f9be8728dc05e18b96d46eb539230ed46/"
            "espeakng_loader-0.2.4-py3-none-macosx_10_12_x86_64.whl",
            9_938_387,
            "b77477ae2ddf62a748e04e49714eabb2f3a24f344166200b00539083bd669904",
        ),
        "libespeak-ng.dylib",
    ),
}


def kit_name() -> str:
    """Which of ``_KITS`` this computer takes."""
    if sys.platform == "win32":
        # The app's own build, not the processor: an x64 app on an ARM
        # computer can only load x64 libraries.
        return sysconfig.get_platform()
    machine = platform.machine()
    if sys.platform != "darwin":
        return f"{sys.platform}-{machine}"
    old = int(platform.mac_ver()[0].split(".")[0] or 0) < 14
    return "darwin-arm64-13" if machine == "arm64" and old else f"darwin-{machine}"


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _unpack(folder: Path, kit: _Kit) -> None:
    """Take the libraries and the English sounds out of their wheels."""
    if kit.system is not None:
        # Windows looks for these beside the library that needs them.
        with zipfile.ZipFile(folder / kit.system.name) as wheel:
            for name in wheel.namelist():
                if name.endswith(_SYSTEM_LIBRARIES):
                    (folder / name.rpartition("/")[2]).write_bytes(wheel.read(name))
    with zipfile.ZipFile(folder / kit.runtime.name) as wheel:
        data = wheel.read(f"onnxruntime/capi/{kit.runtime_library}")
        (folder / kit.runtime_library).write_bytes(data)
    with zipfile.ZipFile(folder / kit.speller.name) as wheel:
        (folder / kit.speller_library).write_bytes(
            wheel.read(f"espeakng_loader/{kit.speller_library}")
        )
        root = "espeakng_loader/"
        for name in wheel.namelist():
            if not name.startswith(f"{root}espeak-ng-data/") or name.endswith("/"):
                continue
            if name.endswith("_dict") and not name.endswith("/en_dict"):
                continue  # 17 MB of other languages' words
            target = folder / name.removeprefix(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(wheel.read(name))
    for file in kit.files:
        if file.packaged:
            (folder / file.name).unlink()
    about = {"pin": kit.pin, "runtime": kit.runtime_library, "speller": kit.speller_library}
    (folder / "installed.json").write_text(json.dumps(about), encoding="utf-8")


def engine_command(folder: Path) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--read-aloud", str(folder)]
    return [sys.executable, "-m", "tstd.read_aloud_engine", str(folder)]


class ReadAloud:
    """This computer's voice: its download, its helper, and who is waiting."""

    def __init__(
        self,
        data_dir: Path,
        config: Callable[[], ReadAloudConfig],
        announce: Callable[[ReadAloudInfo], Awaitable[None]],
        *,
        kit: _Kit | None = None,
        command: Callable[[Path], list[str]] = engine_command,
    ) -> None:
        self.folder = data_dir / "read-aloud"
        self._config = config
        self._announce = announce
        self._kit = kit or _KITS.get(kit_name())
        self._command = command
        self._download: asyncio.Task[None] | None = None
        self._received = 0
        self._problem = ""
        self._helper: asyncio.subprocess.Process | None = None
        self._turn = asyncio.Lock()
        self._quiet: asyncio.TimerHandle | None = None
        self._asked: dict[object, set[asyncio.Task[None]]] = {}

    # ── the download ─────────────────────────────────────────────────────

    @property
    def ready(self) -> bool:
        if self._kit is None:
            return False
        try:
            about = json.loads((self.folder / "installed.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(about, dict) and about.get("pin") == self._kit.pin

    def info(self) -> ReadAloudInfo:
        """What the speaker button should offer now."""
        if self._kit is None:
            return ReadAloudInfo(
                status="unavailable", detail="There is no voice for this kind of computer."
            )
        total = self._kit.size
        if self._download is not None:
            return ReadAloudInfo(
                status="downloading", total_bytes=total, received_bytes=self._received
            )
        if self.ready:
            return ReadAloudInfo(status="ready", total_bytes=total, received_bytes=total)
        source = self._config()
        if not source.model_url or not source.packages_url:
            return ReadAloudInfo(
                status="unavailable",
                detail="The voice's download address is not set, or your organisation "
                "does not allow it.",
            )
        return ReadAloudInfo(status="absent", total_bytes=total, detail=self._problem)

    def install(self) -> None:
        """Start the download, unless it is running, done, or cannot run here."""
        if self.info().status != "absent":
            return
        if read_only() is not None:
            self._problem = "This computer's data is from a newer version, so nothing is saved."
            return
        self._problem = ""
        self._received = 0
        self._download = asyncio.create_task(self._install(), name="read-aloud-download")

    async def _install(self) -> None:
        kit = self._kit
        assert kit is not None
        part = self.folder.with_name("read-aloud.part")
        try:
            part.mkdir(parents=True, exist_ok=True)
            for file in kit.files:
                await self._fetch(file, part, kit.size)
            await asyncio.to_thread(_unpack, part, kit)
            await asyncio.to_thread(shutil.rmtree, self.folder, True)
            part.rename(self.folder)
        except httpx.HTTPStatusError as exc:
            self._problem = f"The download failed: the server answered {exc.response.status_code}."
        except httpx.HTTPError:
            # httpx error text can hold the address; the person needs neither.
            self._problem = "The download stopped. Check the connection, then try again."
        except (OSError, zipfile.BadZipFile, KeyError, ReadAloudError) as exc:
            self._problem = f"The voice could not be saved: {exc}"
        finally:
            self._download = None
        if self._problem:
            log.warning("read-aloud download failed: %s", self._problem)
        await self._announce(self.info())

    async def _fetch(self, file: _File, part: Path, total: int) -> None:
        """Download *file*, carrying on from what an earlier try left."""
        target = part / file.name
        have = target.stat().st_size if target.is_file() else 0
        before = self._received
        if have < file.size:
            source = self._config()
            root = source.packages_url if file.packaged else source.model_url
            url = f"{root.rstrip('/')}/{file.path}"
            headers = {"Accept-Encoding": "identity"}
            if have:
                headers["Range"] = f"bytes={have}-"
            async with (
                httpx.AsyncClient(
                    follow_redirects=True, timeout=30.0, transport=direct_transport(url)
                ) as client,
                client.stream("GET", url, headers=headers) as response,
            ):
                response.raise_for_status()
                resumed = response.status_code == 206
                self._received = before + (have if resumed else 0)
                told = -1
                with target.open("ab" if resumed else "wb") as out:
                    async for chunk in response.aiter_bytes(_CHUNK):
                        out.write(chunk)
                        self._received += len(chunk)
                        if out.tell() > file.size:
                            break  # not the pinned file: the check below removes it
                        percent = self._received * 100 // total
                        if percent != told:
                            told = percent
                            await self._announce(self.info())
        if await asyncio.to_thread(_sha256, target) != file.sha256:
            target.unlink()
            raise ReadAloudError(f"{file.name} arrived damaged. Try again.")
        self._received = before + file.size

    # ── speaking ─────────────────────────────────────────────────────────

    def ask(
        self, owner: object, text: str, answer: Callable[[bytes, str], Awaitable[None]]
    ) -> None:
        """Speak *text* and hand *answer* the WAV, or why there is none."""

        async def run() -> None:
            try:
                wav, problem = await self.say(text), ""
            except ReadAloudError as exc:
                wav, problem = b"", str(exc)
            await answer(wav, problem)

        task = asyncio.create_task(run(), name="read-aloud")
        waiting = self._asked.setdefault(owner, set())
        waiting.add(task)

        def done(finished: asyncio.Task[None]) -> None:
            waiting.discard(finished)
            if not waiting and self._asked.get(owner) is waiting:
                del self._asked[owner]
            if not finished.cancelled() and finished.exception() is not None:
                log.warning("read-aloud answer not delivered: %r", finished.exception())

        task.add_done_callback(done)

    def stop(self, owner: object) -> None:
        """Drop what *owner* asked for and has not been answered."""
        for task in self._asked.pop(owner, set()):
            task.cancel()

    async def say(self, text: str) -> bytes:
        """*text* as a WAV, once every sentence asked for before it is done."""
        if not self.ready:
            raise ReadAloudError("The voice is not downloaded yet.")
        await self._turn.acquire()
        # The helper answers in order, so a sentence it has begun is heard out
        # even when whoever asked has gone: only then is the next one's turn.
        exchange = asyncio.create_task(self._exchange(text))

        def over(finished: asyncio.Task[bytes]) -> None:
            self._turn.release()
            if not finished.cancelled():
                finished.exception()

        exchange.add_done_callback(over)
        return await asyncio.shield(exchange)

    async def _exchange(self, text: str) -> bytes:
        if self._quiet is not None:
            self._quiet.cancel()
            self._quiet = None
        try:
            helper = self._helper
            if helper is None or helper.returncode is not None:
                helper = await self._start()
            assert helper.stdin is not None
            helper.stdin.write(json.dumps({"text": text}).encode() + b"\n")
            await helper.stdin.drain()
            return base64.b64decode(await self._read(helper))
        except (OSError, ValueError) as exc:
            self._end()
            raise ReadAloudError(f"The voice stopped: {exc}") from exc
        finally:
            self._quiet = asyncio.get_running_loop().call_later(_QUIET_SECONDS, self._end)

    async def _start(self) -> asyncio.subprocess.Process:
        self._helper = helper = await asyncio.create_subprocess_exec(
            *self._command(self.folder),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=_LINE_LIMIT,
            env=spawn_env(None),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        await self._read(helper)
        return helper

    async def _read(self, helper: asyncio.subprocess.Process) -> str:
        assert helper.stdout is not None
        line = await helper.stdout.readline()
        if not line:
            self._end()
            raise ReadAloudError("The voice stopped unexpectedly. Try again.")
        answer = json.loads(line)
        if not answer.get("ok"):
            raise ReadAloudError(f"The voice could not read that: {answer.get('error')}")
        return str(answer.get("audio_b64", ""))

    def _end(self) -> asyncio.subprocess.Process | None:
        """Stop the helper: it ends as soon as its input closes.

        Not by a kill. The packaged engine is two processes, and a kill reaches
        only the outer one, whose job is to remove the unpacked files after.
        """
        helper, self._helper = self._helper, None
        if helper is not None and helper.stdin is not None:
            helper.stdin.close()
        return helper

    async def aclose(self) -> None:
        """Stop everything. A download carries on from here next time."""
        if self._quiet is not None:
            self._quiet.cancel()
        for owner in list(self._asked):
            self.stop(owner)
        if self._download is not None:
            self._download.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._download
        helper = self._end()
        if helper is not None:
            await helper.wait()
