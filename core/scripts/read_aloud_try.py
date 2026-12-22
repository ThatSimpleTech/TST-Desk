"""Fetch the real read-aloud voice for this computer and speak with it (TD-5509).

The tests use stand-ins, so this is what shows that the pinned libraries load
and make a sound on a given system: about 130 MB comes down each time.

    uv run python scripts/read_aloud_try.py [--engine PATH] [--wav OUT.wav]

``--engine`` is a packaged ``tstd`` to speak with, in place of this checkout.
Exits 1 when anything on the way fails or the sound is silent.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import tempfile
import time
import wave
from array import array
from pathlib import Path

from tstd.config import default_config_yaml, load_config
from tstd.protocol import ReadAloudInfo
from tstd.read_aloud import ReadAloud, engine_command, kit_name

SENTENCES = (
    "The build finished in four minutes.",
    "Every test passed, so the new version is ready to go out whenever you are.",
)


async def _nobody(_state: ReadAloudInfo) -> None:
    return


async def speak(engine: Path | None) -> bytes:
    """The last sentence as a WAV, or nothing when something went wrong."""
    sound = b""
    with tempfile.TemporaryDirectory(prefix="tst-read-aloud-", ignore_cleanup_errors=True) as tmp:
        shipped = Path(tmp) / "config.yaml"
        shipped.write_text(default_config_yaml(), encoding="utf-8")
        config = load_config(shipped).read_aloud
        voice = ReadAloud(
            Path(tmp),
            lambda: config,
            _nobody,
            command=(lambda folder: [str(engine), "--read-aloud", str(folder)])
            if engine
            else engine_command,
        )
        began = time.monotonic()
        voice.install()
        if voice._download is not None:
            await voice._download
        state = voice.info()
        print(f"{kit_name()}: {state.status} {state.detail}", flush=True)
        if state.status != "ready":
            return b""
        print(f"{state.total_bytes:,} bytes in {time.monotonic() - began:.1f} s", flush=True)
        try:
            for sentence in SENTENCES:
                began = time.monotonic()
                sound = await voice.say(sentence)
                took = time.monotonic() - began
                with wave.open(io.BytesIO(sound)) as wav:
                    length = wav.getnframes() / wav.getframerate()
                    loudest = max(map(abs, array("h", wav.readframes(wav.getnframes()))))
                print(f"{length:.2f} s of sound in {took:.2f} s, loudest {loudest}", flush=True)
                if length < 1 or loudest < 1_000:
                    return b""
        finally:
            await voice.aclose()
    return sound


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--wav", type=Path)
    args = parser.parse_args()
    engine = args.engine.resolve() if args.engine else None
    sound = asyncio.run(speak(engine))
    if sound and args.wav:
        args.wav.write_bytes(sound)
    return 0 if sound else 1


if __name__ == "__main__":
    raise SystemExit(main())
