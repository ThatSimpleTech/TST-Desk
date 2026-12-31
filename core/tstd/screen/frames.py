"""Persist a screenshot under the session dir and emit ``screen_frame``.

Browser (TD-1710) and desktop (TD-3401) share this write. Path, not
bytes, on the wire. The PNG and a text data-URL sidecar sit in
``sessions/<id>/screens/`` — the same wall ``read_text_file`` already
honours for artifacts.
"""

from __future__ import annotations

import asyncio
import base64
import os
import struct
import uuid
from pathlib import Path
from typing import Any

from ..data_writes import write_off_loop
from ..held_folder import held
from ..protocol import ScreenFrame
from ..scratch import ensure_scratch

_SCREENS = "screens"
_ANEW = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
_ANEW |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)


def png_size(data: bytes) -> tuple[int, int]:
    """Read width and height from a PNG IHDR. ``(0, 0)`` if not a PNG."""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return (0, 0)
    width, height = struct.unpack(">II", data[16:24])
    return (int(width), int(height))


def persist_dir_of(session: object) -> Path | None:
    """Session persist directory if the daemon attached one."""
    raw = getattr(session, "persist_dir", None)
    if raw is None:
        return None
    return Path(raw)


def _write_new(path: Path, data: bytes) -> None:
    """A picture of somebody's screen is for them alone (TD-5591)."""
    with open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
        file.write(data)


def _write_pair(dest_dir: Path, png: bytes) -> str:
    dest_dir.mkdir(parents=True, exist_ok=True)
    stem = uuid.uuid4().hex
    png_name = f"{stem}.png"
    _write_new(dest_dir / png_name, png)
    _write_new(dest_dir / f"{stem}.dataurl", b"data:image/png;base64," + base64.b64encode(png))
    return f"{_SCREENS}/{png_name}"


async def persist_screen_frame(
    session: object,
    png: bytes,
    *,
    tool_call_id: str | None = None,
) -> dict[str, Any]:
    """Write the PNG, emit ``screen_frame``, return path and size for the tool."""
    width, height = png_size(png)
    persist = persist_dir_of(session)
    path = ""
    if persist is not None:
        path = await write_off_loop(_write_pair, persist / _SCREENS, png)
        log = getattr(session, "event_log", None)
        add = getattr(log, "add", None) if log is not None else None
        session_id = getattr(session, "id", None)
        if add is not None and isinstance(session_id, str):
            await add(
                ScreenFrame(
                    session_id=session_id,
                    path=path,
                    mime="image/png",
                    width=width,
                    height=height,
                    tool_call_id=tool_call_id,
                    seq=1,
                )
            )
    return {"path": path, "width": width, "height": height, "mime": "image/png"}


def _write_copy(scratch: Path, name: str, png: bytes) -> str | None:
    if not ensure_scratch(scratch):
        return None
    try:
        # The agent's commands can write there too (TD-5592).
        with held(scratch / _SCREENS, scratch, make=True) as folder:
            fd = os.open(folder / name, _ANEW, 0o666)
        with open(fd, "wb") as file:
            file.write(png)
    except OSError:
        return None
    # ``<workspace>/.tst/scratch/<chat id>`` is the folder's fixed shape.
    return (scratch / _SCREENS / name).relative_to(scratch.parents[2]).as_posix()


async def save_for_model(session: object, frame: dict[str, Any], png: bytes) -> str | None:
    """Copy a saved screenshot to where the model's tools can open it.

    The saved file is in the session's own folder, outside the workspace, so
    ``fs_read`` could never open the path the tool used to report. The copy
    goes in the chat's scratch folder and the path is relative to the
    workspace. ``None`` when there is no such folder: no path is better than
    one that does not open.
    """
    scratch = getattr(session, "scratch_path", None)
    if not isinstance(scratch, Path) or not frame["path"]:
        return None
    return await asyncio.to_thread(_write_copy, scratch, Path(frame["path"]).name, png)
