"""The OS log for ``audit.forward: oslog`` (TD-5422), never over the network.

- Linux: the local syslog socket ``/dev/log`` (a UNIX datagram socket), which
  systemd-journald or the syslog daemon reads.
- macOS: the local syslog socket ``/var/run/syslog``, which feeds the system log.
- Windows: the Application event log, through ``RegisterEventSourceW`` and
  ``ReportEventW`` (advapi32, by ctypes: no new dependency), with the source
  ``TST Desk``. The source is not registered (that needs an administrator),
  so Event Viewer prefixes the entry with a note that the event's description
  could not be found; the entry's text is the row.

An entry is one row's JSON (:func:`tstd.audit_forward.line`); on the syslog
socket it is sent as ``<14>tst-desk-audit[pid]: <json>`` (facility user,
severity info), so ``journalctl -t tst-desk-audit`` lists them. An entry longer
than the OS log takes is cut or refused by it; a refusal counts as a failed
forward. A send never waits (the socket is non-blocking): a full queue fails
that entry. Only ``AF_UNIX`` sockets are made here: no address, no UDP, no TCP.

The OS log is wider-read than the data folder: on Linux the system journal is
readable by the ``adm`` and ``systemd-journal`` groups, and on Windows the
Application event log normally by any local user.
"""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from typing import Protocol

#: The name the entries carry in the syslog and the journal.
SYSLOG_IDENT = "tst-desk-audit"
#: ``<PRI>``: facility user (1) * 8 + severity info (6).
SYSLOG_PRI = 14
#: The Windows event log source.
EVENT_SOURCE = "TST Desk"
EVENT_ID = 1
_EVENTLOG_INFORMATION_TYPE = 0x0004


def syslog_socket_path() -> Path:
    """This computer's local syslog socket."""
    if sys.platform == "darwin":
        return Path("/var/run/syslog")
    return Path("/dev/log")


class OsLog(Protocol):
    def put(self, text: str) -> None: ...

    def close(self) -> None: ...


class SyslogSocket:
    """Entries on a local syslog UNIX datagram socket."""

    def __init__(self, path: Path) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        # Never wait: a log daemon that stops reading must not hold up an
        # audit write. A full queue (EAGAIN, ENOBUFS) fails that one entry.
        sock.setblocking(False)
        try:
            sock.connect(str(path))
        except BaseException:
            sock.close()
            raise
        self._sock = sock
        self._prefix = f"<{SYSLOG_PRI}>{SYSLOG_IDENT}[{os.getpid()}]: "

    def put(self, text: str) -> None:
        self._sock.send((self._prefix + text).encode("utf-8", "surrogatepass"))

    def close(self) -> None:
        self._sock.close()


class EventLogApi(Protocol):
    """The three advapi32 calls the event log takes, as Python calls."""

    def register(self, source: str) -> int: ...

    def report(self, handle: int, text: str) -> bool: ...

    def deregister(self, handle: int) -> None: ...

    def last_error(self) -> OSError: ...


class EventLog:
    """Entries in the Windows Application event log."""

    def __init__(self, api: EventLogApi) -> None:
        handle = api.register(EVENT_SOURCE)
        if not handle:
            raise api.last_error()
        self._api = api
        self._handle: int | None = handle

    def put(self, text: str) -> None:
        if self._handle is None or not self._api.report(self._handle, text):
            raise self._api.last_error()

    def close(self) -> None:
        if self._handle is not None:
            self._api.deregister(self._handle)
            self._handle = None


def _advapi32() -> EventLogApi:
    """The real advapi32 calls. Windows only."""
    if sys.platform != "win32":
        raise OSError("the Windows event log is only on Windows")
    import ctypes
    from ctypes import wintypes

    lib = ctypes.WinDLL("advapi32", use_last_error=True)
    register = lib.RegisterEventSourceW
    register.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    register.restype = wintypes.HANDLE
    report = lib.ReportEventW
    report.argtypes = [
        wintypes.HANDLE,
        wintypes.WORD,
        wintypes.WORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.WORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPCWSTR),
        ctypes.c_void_p,
    ]
    report.restype = wintypes.BOOL
    deregister = lib.DeregisterEventSource
    deregister.argtypes = [wintypes.HANDLE]
    deregister.restype = wintypes.BOOL

    class _Api:
        def register(self, source: str) -> int:
            return int(register(None, source) or 0)

        def report(self, handle: int, text: str) -> bool:
            strings = (wintypes.LPCWSTR * 1)(text)
            return bool(
                report(handle, _EVENTLOG_INFORMATION_TYPE, 0, EVENT_ID, None, 1, 0, strings, None)
            )

        def deregister(self, handle: int) -> None:
            deregister(handle)

        def last_error(self) -> OSError:
            return ctypes.WinError(ctypes.get_last_error())

    return _Api()


def open_os_log() -> OsLog:
    """This computer's OS log, opened. Raises OSError when it cannot be reached."""
    if sys.platform == "win32":
        return EventLog(_advapi32())
    return SyslogSocket(syslog_socket_path())
