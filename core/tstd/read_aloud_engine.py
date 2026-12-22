"""The read-aloud voice: text in, a WAV out (TD-5509).

Runs as its own process (``tstd --read-aloud DIR``), so a fault in the
downloaded libraries ends this helper and never the daemon with its running
sessions, and the model's memory goes back to the system when it exits.

``DIR`` is the folder :mod:`tstd.read_aloud` downloaded: Kokoro as an ONNX
model, one voice, ONNX Runtime, and espeak-ng, which turns words into sounds.
Both libraries are called through ``ctypes`` with the standard library only,
so the app itself ships nothing extra and starts no slower.

One JSON object per line. ``{"text": ...}`` on stdin is answered on stdout by
``{"ok": true, "audio_b64": ...}`` or ``{"ok": false, "error": ...}``. The
first line out is ``{"ok": true}`` once the voice is loaded. Closing stdin ends
the process at once, in the middle of a sentence too.
"""

# The symbols below are phonetic spelling, not mistyped letters.
# ruff: noqa: RUF001

from __future__ import annotations

import base64
import ctypes as c
import io
import json
import os
import queue
import re
import sys
import threading
import wave
from array import array
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

SAMPLE_RATE = 24_000
_STYLE = 256  # floats in one row of the voice file
_MAX_SOUNDS = 509  # Kokoro's context is 512: this, a pad each side, one spare

# Position of each call in ONNX Runtime's ``OrtApi`` table. The table only
# ever grows at its end, so these hold for every release from 1.18 on.
_API_VERSION = 18
_ORT = {
    "GetErrorMessage": 2,
    "CreateEnv": 3,
    "CreateSession": 7,
    "Run": 9,
    "CreateSessionOptions": 10,
    "SetIntraOpNumThreads": 24,
    "SetInterOpNumThreads": 25,
    "CreateTensorWithDataAsOrtValue": 49,
    "GetTensorMutableData": 51,
    "GetTensorShapeElementCount": 64,
    "GetTensorTypeAndShape": 65,
    "CreateCpuMemoryInfo": 69,
    "ReleaseStatus": 93,
    "ReleaseValue": 96,
    "ReleaseTensorTypeAndShapeInfo": 99,
}
_FLOAT, _INT64 = 1, 7  # ONNXTensorElementDataType

# espeak-ng's sounds to the ones Kokoro was trained on (US English). The table
# is Kokoro's own, from misaki's espeak fallback; longest first.
_SOUNDS = (
    ("ʔˌn\u0329", "ʔn"),
    ("ʔn\u0329", "ʔn"),
    ("a^ɪ", "I"),
    ("a^ʊ", "W"),
    ("d^ʒ", "ʤ"),
    ("e^ɪ", "A"),
    ("t^ʃ", "ʧ"),
    ("ɔ^ɪ", "Y"),
    ("ə^l", "ᵊl"),
    ("o^ʊ", "O"),
    ("ʲo", "jo"),
    ("ʲə", "jə"),
    ("e", "A"),
    ("ʲ", ""),
    ("ɚ", "əɹ"),
    ("r", "ɹ"),
    ("x", "k"),
    ("ç", "k"),
    ("ɐ", "ə"),
    ("ɬ", "l"),
    ("\u0303", ""),
)
_SOUNDS_AFTER = (
    ("ɹɹ", "ɹ"),  # "over a": espeak links the words, one r is enough
    ("ɜːɹ", "ɜɹ"),
    ("ɜː", "ɜɹ"),
    ("ɪə", "iə"),
    ("ː", ""),
    ("o", "ɔ"),
    ("ɾ", "T"),
    ("ʔ", "t"),
    ("^", ""),
)

# Marks Kokoro reads as pauses and tone. One inside a word or a number
# ("4.5", "13,033") is part of it, so only a mark with space after it splits,
# and the full stop of "Dr. Smith" does not.
_MARKS = re.compile(
    r"\s*(?<!\b(?:Dr|Mr|Ms|St|vs))(?<!\bMrs)(?<!\b(?:e\.g|i\.e))"
    r"([;:,.!?…—]+[\"”')]*)(?=\s|$)\s*|\s+[—–-]+\s+"
)


def to_kokoro(ipa: str) -> str:
    """espeak-ng's IPA (tied with ``^``) as the symbols Kokoro knows."""
    for old, new in _SOUNDS:
        ipa = ipa.replace(old, new)
    ipa = re.sub(r"(\S)\u0329", r"ᵊ\1", ipa).replace("\u0329", "")
    for old, new in _SOUNDS_AFTER:
        ipa = ipa.replace(old, new)
    return ipa


def clauses(text: str) -> Iterator[tuple[str, str]]:
    """*text* as (words, the mark that ends them) pairs."""
    at = 0
    for found in _MARKS.finditer(text):
        mark = (found.group(1) or "—").strip("\"”')")[-1:]
        yield text[at : found.start()].strip(), mark
        at = found.end()
    if text[at:].strip():
        yield text[at:].strip(), ""


def pieces(sounds: str, limit: int = _MAX_SOUNDS) -> Iterator[str]:
    """*sounds* in runs the model can take, cut at a space where there is one."""
    while len(sounds) > limit:
        cut = sounds.rfind(" ", 1, limit)
        cut = cut if cut > 0 else limit
        yield sounds[:cut]
        sounds = sounds[cut:].lstrip()
    if sounds:
        yield sounds


def trim(samples: array[float]) -> array[float]:
    """Drop the long silence Kokoro puts around a sentence, keep a breath."""
    loud = [i for i in range(0, len(samples), 120) if abs(samples[i]) > 0.01]
    if not loud:
        return samples
    return samples[max(0, loud[0] - 1_800) : loud[-1] + 6_000]


def to_wav(samples: array[float]) -> bytes:
    pcm = array("h", (int(max(-1.0, min(1.0, s)) * 32_767) for s in samples))
    if sys.byteorder == "big":
        pcm.byteswap()
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm.tobytes())
    return out.getvalue()


class _Speller:
    """espeak-ng, used only to spell words as sounds."""

    def __init__(self, library: Path) -> None:
        self._lib = c.CDLL(str(library))
        self._lib.espeak_TextToPhonemes.restype = c.c_char_p
        self._lib.espeak_TextToPhonemes.argtypes = [c.POINTER(c.c_char_p), c.c_int, c.c_int]
        # A relative path: espeak-ng opens files by the narrow name on
        # Windows, where a user folder such as "José" would not be found.
        if self._lib.espeak_Initialize(1, 0, b".", 0) <= 0:
            raise RuntimeError("the pronunciation data could not be read")
        if self._lib.espeak_SetVoiceByName(b"en-us") != 0:
            raise RuntimeError("the English pronunciation data is missing")

    def __call__(self, words: str) -> str:
        rest = c.c_char_p(words.encode("utf-8"))
        said: list[str] = []
        while rest.value:
            # 1: the text is UTF-8. 0x82: IPA, its pairs tied with "^".
            part = self._lib.espeak_TextToPhonemes(c.byref(rest), 1, 0x82 | ord("^") << 8)
            if part:
                said.append(part.decode("utf-8", "replace").strip())
        return " ".join(said)


class _Runtime:
    """The few ONNX Runtime calls one model needs, through its C table."""

    def __init__(self, library: Path, model: Path, threads: int) -> None:
        lib = c.CDLL(str(library))
        lib.OrtGetApiBase.restype = c.POINTER(c.CFUNCTYPE(c.c_void_p, c.c_uint32))
        table = lib.OrtGetApiBase()[0](_API_VERSION)
        if not table:
            raise RuntimeError("the voice's runtime is too old")
        self._table = c.cast(table, c.POINTER(c.c_void_p))
        env, options = c.c_void_p(), c.c_void_p()
        self._session, self._memory = c.c_void_p(), c.c_void_p()
        self._do("CreateEnv", c.c_int(3), c.c_char_p(b"read-aloud"), c.byref(env))
        self._do("CreateSessionOptions", c.byref(options))
        self._do("SetIntraOpNumThreads", options, c.c_int(threads))
        self._do("SetInterOpNumThreads", options, c.c_int(1))
        path = c.c_wchar_p(str(model)) if os.name == "nt" else c.c_char_p(os.fsencode(model))
        self._do("CreateSession", env, path, options, c.byref(self._session))
        self._do("CreateCpuMemoryInfo", c.c_int(1), c.c_int(0), c.byref(self._memory))

    def _call(self, name: str, restype: Any) -> Callable[..., Any]:
        """The table's function *name*; arguments are passed as given."""
        return c.CFUNCTYPE(restype)(self._table[_ORT[name]])

    def _do(self, name: str, *args: Any) -> None:
        status = self._call(name, c.c_void_p)(*args)
        if status:
            text = self._call("GetErrorMessage", c.c_char_p)(c.c_void_p(status))
            self._call("ReleaseStatus", None)(c.c_void_p(status))
            raise RuntimeError((text or b"").decode("utf-8", "replace"))

    def _tensor(self, data: array[Any], shape: tuple[int, ...], kind: int) -> c.c_void_p:
        value = c.c_void_p()
        address, count = data.buffer_info()
        self._do(
            "CreateTensorWithDataAsOrtValue",
            self._memory,
            c.c_void_p(address),
            c.c_size_t(count * data.itemsize),
            (c.c_int64 * len(shape))(*shape),
            c.c_size_t(len(shape)),
            c.c_int(kind),
            c.byref(value),
        )
        return value

    def __call__(self, ids: list[int], style: array[float]) -> array[float]:
        # The arrays stay referenced until Run returns: the tensors borrow them.
        tokens, speed = array("q", [0, *ids, 0]), array("f", [1.0])
        values = [
            self._tensor(tokens, (1, len(tokens)), _INT64),
            self._tensor(style, (1, _STYLE), _FLOAT),
            self._tensor(speed, (1,), _FLOAT),
        ]
        made, shape = c.c_void_p(), c.c_void_p()
        try:
            self._do(
                "Run",
                self._session,
                None,
                (c.c_char_p * 3)(b"input_ids", b"style", b"speed"),
                (c.c_void_p * 3)(*values),
                c.c_size_t(3),
                (c.c_char_p * 1)(b"waveform"),
                c.c_size_t(1),
                c.byref(made),
            )
            count, data = c.c_size_t(), c.c_void_p()
            self._do("GetTensorTypeAndShape", made, c.byref(shape))
            self._do("GetTensorShapeElementCount", shape, c.byref(count))
            self._do("GetTensorMutableData", made, c.byref(data))
            samples = array("f")
            samples.frombytes(c.string_at(data, count.value * samples.itemsize))
            return samples
        finally:
            self._call("ReleaseTensorTypeAndShapeInfo", None)(shape)
            for value in (made, *values):
                self._call("ReleaseValue", None)(value)


class Voice:
    """Kokoro, loaded from *folder*."""

    def __init__(self, folder: Path) -> None:
        folder = folder.resolve()
        os.chdir(folder)
        about = json.loads((folder / "installed.json").read_text(encoding="utf-8"))
        self._spell = _Speller(folder / about["speller"])
        self._run = _Runtime(
            folder / about["runtime"], folder / "model.onnx", max(1, min(4, os.cpu_count() or 1))
        )
        tokenizer = json.loads((folder / "tokenizer.json").read_text(encoding="utf-8"))
        self._ids: dict[str, int] = tokenizer["model"]["vocab"]
        self._styles = array("f")
        self._styles.frombytes((folder / "voice.bin").read_bytes())

    def sounds(self, text: str) -> str:
        """*text* as Kokoro's symbols, its pauses kept."""
        spoken = " ".join(
            f"{to_kokoro(self._spell(words)) if words else ''}{mark}"
            for words, mark in clauses(text)
        )
        return "".join(s for s in spoken if s in self._ids).strip()

    def say(self, text: str) -> bytes:
        """*text* spoken, as a WAV. Empty when there is nothing to say."""
        heard = array("f")
        for part in pieces(self.sounds(text)):
            row = min(len(part), len(self._styles) // _STYLE) - 1
            style = self._styles[row * _STYLE : (row + 1) * _STYLE]
            heard.extend(trim(self._run([self._ids[s] for s in part], style)))
        return to_wav(heard) if heard else b""


def serve(folder: Path) -> int:
    """Answer requests on stdin until it closes. Returns only without a voice."""
    # Only answers belong on stdout: a library that prints goes to stderr.
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    os.dup2(2, 1)

    def answer(**fields: object) -> None:
        answers.write(json.dumps(fields) + "\n")
        answers.flush()

    try:
        voice = Voice(folder)
    except (OSError, ValueError, KeyError, AttributeError, RuntimeError) as exc:
        answer(ok=False, error=f"{type(exc).__name__}: {exc}")
        return 1
    requests: queue.SimpleQueue[bytes] = queue.SimpleQueue()

    def listen() -> None:
        for line in sys.stdin.buffer:
            requests.put(line)
        os._exit(0)  # the app stopped the voice or is gone: nobody hears the rest

    threading.Thread(target=listen, daemon=True).start()
    answer(ok=True)
    while True:
        try:
            wav = voice.say(json.loads(requests.get())["text"])
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            answer(ok=False, error=f"{type(exc).__name__}: {exc}")
        else:
            answer(ok=True, audio_b64=base64.b64encode(wav).decode("ascii"))


if __name__ == "__main__":
    raise SystemExit(serve(Path(sys.argv[1])))
