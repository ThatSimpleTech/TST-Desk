"""The Windows half of the managed policy check (TD-5419).

The folder comes from the known-folder API, not ``%ProgramData%``: an
environment variable the person sets could point the daemon at a folder
with no policy in it. The owner must be SYSTEM, the Administrators group
or TrustedInstaller, and this user must be refused every kind of write:
its data, its attributes (a read-only flag the user could clear), its
permissions, its owner, and deleting it.
"""

from __future__ import annotations

import ctypes
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Any

_FOLDERID_PROGRAM_DATA = uuid.UUID("62AB5D82-FDC1-4DC3-A9DD-070D1D495D97")
_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x1
_WIN_LOCAL_SYSTEM_SID = 22
_WIN_BUILTIN_ADMINISTRATORS_SID = 26
_TRUSTED_INSTALLER = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
_OPEN_EXISTING = 3
_SHARE_ALL = 0x1 | 0x2 | 0x4
_ERROR_ACCESS_DENIED = 5
_INVALID_HANDLE = ctypes.c_void_p(-1).value
# FILE_WRITE_DATA, FILE_APPEND_DATA, FILE_WRITE_EA, FILE_WRITE_ATTRIBUTES,
# DELETE, WRITE_DAC, WRITE_OWNER: any one of them lets the user change it.
_WRITE_RIGHTS = (0x0002, 0x0004, 0x0010, 0x0100, 0x00010000, 0x00040000, 0x00080000)


class _Guid(ctypes.Structure):
    _fields_ = [
        ("data1", wintypes.DWORD),
        ("data2", wintypes.WORD),
        ("data3", wintypes.WORD),
        ("data4", ctypes.c_ubyte * 8),
    ]


def _guid(value: uuid.UUID) -> _Guid:
    out = _Guid(value.fields[0], value.fields[1], value.fields[2])
    for i, byte in enumerate(value.bytes[8:]):
        out.data4[i] = byte
    return out


def _dll(name: str) -> Any:
    return ctypes.WinDLL(name, use_last_error=True)  # type: ignore[attr-defined]


def program_data() -> Path:
    """The machine-wide ProgramData folder, as Windows itself records it."""
    shell32, ole32 = _dll("shell32"), _dll("ole32")
    raw = ctypes.c_void_p()
    folder = _guid(_FOLDERID_PROGRAM_DATA)
    result = shell32.SHGetKnownFolderPath(ctypes.byref(folder), 0, None, ctypes.byref(raw))
    try:
        if result != 0 or not raw.value:
            raise OSError(f"SHGetKnownFolderPath failed ({result & 0xFFFFFFFF:#x})")
        return Path(ctypes.wstring_at(raw.value))
    finally:
        ole32.CoTaskMemFree(raw)


def untrusted_reason(path: Path) -> str:
    """Why *path* is not a policy only an administrator controls; "" when it is."""
    advapi, kernel = _dll("advapi32"), _dll("kernel32")
    owner, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    status = advapi.GetNamedSecurityInfoW(
        str(path),
        _SE_FILE_OBJECT,
        _OWNER_SECURITY_INFORMATION,
        ctypes.byref(owner),
        None,
        None,
        None,
        ctypes.byref(descriptor),
    )
    if status != 0:
        return f"its owner could not be read (error {status})"
    try:
        text = _sid_text(advapi, kernel, owner)
        trusted = (
            advapi.IsWellKnownSid(owner, _WIN_LOCAL_SYSTEM_SID)
            or advapi.IsWellKnownSid(owner, _WIN_BUILTIN_ADMINISTRATORS_SID)
            or text == _TRUSTED_INSTALLER
        )
    finally:
        kernel.LocalFree(descriptor)
    if not trusted:
        return f"it is owned by {text}, not SYSTEM or the Administrators group"
    return _write_probe(kernel, path)


def _write_probe(kernel: Any, path: Path) -> str:
    """Open *path* for each kind of write without writing; any success is a reason."""
    kernel.CreateFileW.restype = ctypes.c_void_p
    for right in _WRITE_RIGHTS:
        handle = kernel.CreateFileW(str(path), right, _SHARE_ALL, None, _OPEN_EXISTING, 0, None)
        if handle not in (None, _INVALID_HANDLE):
            kernel.CloseHandle(ctypes.c_void_p(handle))
            return "this user can change it"
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
        if error != _ERROR_ACCESS_DENIED:
            return f"who can change it could not be checked (error {error})"
    return ""


def _sid_text(advapi: Any, kernel: Any, sid: ctypes.c_void_p) -> str:
    raw = ctypes.c_void_p()
    if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(raw)):
        return "an unknown account"
    try:
        return ctypes.wstring_at(raw.value) if raw.value else "an unknown account"
    finally:
        kernel.LocalFree(raw)
