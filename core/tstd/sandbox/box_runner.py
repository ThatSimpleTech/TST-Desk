"""The program inside a chat's closed-off space that starts its commands (TD-5592).

``ChatBox`` keeps one bubblewrap open for a chat, and this is what runs in it:
it starts each command as a child and says how it ended, so a server that one
command started is still there for the next. It is single-threaded, because it
forks. It is process 1 of the box, so no command can stop or end it, and what a
command leaves behind becomes its child.

The packaged app runs it as ``tstd --box-runner <fd>``, so no Python is needed
on the computer; a source checkout's own interpreter reads this file from its
input (``-I -S -``), because the box may cover the folder it lies in. So:
standard library only, and nothing of tstd.

*fd* is one end of a pair of sockets to the engine. It takes two messages:

- ``{"id": n}`` with four descriptors: the command (JSON), where its output
  and its errors go, and the *gate*. The child says ``here`` through the gate,
  which tells the engine its process number outside (``SCM_CREDENTIALS``), and
  waits for ``go`` before it becomes the command. The gate then closes by
  itself; an error number comes back through it if there was no such program.
  When the command ends, ``{"id": n, "rc": code}`` goes to the engine.
- ``{"id": n, "family": f}``: a network socket made in here, sent back as it
  is, or an error number. The engine connects it, and so reaches a server in
  the box.

It says ``{"up": 1}`` once, and ``{"quiet": n}`` when nothing of a command is
alive any more, with *n* the last command it was told of.
"""

from __future__ import annotations

import array
import contextlib
import ctypes
import errno
import json
import os
import resource
import select
import signal
import socket
import sys

HERE, GO = b"here", b"go"
_PR_SET_DUMPABLE = 4
#: Python ignores these for itself, and a command would inherit that.
_IGNORED_BY_PYTHON = (signal.SIGPIPE, signal.SIGXFSZ) if os.name == "posix" else ()


def _keep_out() -> None:
    """Shut the runner's descriptors to the commands it starts.

    They are the same user in the same box: without this one of them could
    take the engine's socket out of this process and answer in its place, read
    its environment, or write where its errors go. A command's own process is
    open to others again once it has started.
    """
    if ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl")


def _limits() -> list[tuple[int, int]]:
    """What the system lets this process use; a command inherits it."""
    names = [name for name in dir(resource) if name.startswith("RLIMIT_")]
    return [resource.getrlimit(getattr(resource, name)) for name in names]


def _alive() -> set[str]:
    """The numbers of the processes in the box."""
    return {name for name in os.listdir("/proc") if name.isdigit()}


def _become(command: int, out: int, err: int, gate: socket.socket) -> None:
    """The child: wait for the engine's word, then turn into the command."""
    try:
        os.setsid()
        signal.set_wakeup_fd(-1)
        for name in (*_IGNORED_BY_PYTHON, signal.SIGCHLD):
            signal.signal(name, signal.SIG_DFL)
        null = os.open(os.devnull, os.O_RDONLY)
        for source, target in ((null, 0), (out, 1), (err, 2)):
            os.dup2(source, target)
        gate.send(HERE)
        if gate.recv(len(GO)) != GO:
            return  # the engine gave up on it, or is gone
        with open(command, "rb") as file:
            file.seek(0)
            job = json.load(file)
        os.chdir(job["cwd"].encode("latin-1"))
        argv = [part.encode("latin-1") for part in job["argv"]]
        env = {k.encode("latin-1"): v.encode("latin-1") for k, v in job["env"].items()}
        os.execve(argv[0], argv, env)
    except Exception as e:
        gate.send(str(getattr(e, "errno", None) or errno.EINVAL).encode())
    finally:
        os._exit(127)


def _start(fds: list[int]) -> int | None:
    """Fork the child of one command; its number, or None if there is none."""
    command, out, err, gate_fd = fds
    gate = socket.socket(fileno=gate_fd)
    try:
        pid = os.fork()
        if pid == 0:
            _become(command, out, err, gate)
        return pid
    except OSError as e:
        gate.send(str(e.errno).encode())
        return None
    finally:
        gate.close()
        for fd in (command, out, err):
            os.close(fd)


def run(fd: int) -> int:
    """Serve the engine at *fd* until it closes its end, which ends the box."""
    _keep_out()
    # Process 1 is spared only the signals it has no handler for.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    own = _alive()  # this one, and the network bridge's relay
    limits = _limits()
    engine = socket.socket(fileno=fd)
    engine.set_inheritable(False)
    woken, wake = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
    signal.set_wakeup_fd(wake, warn_on_full_buffer=False)
    signal.signal(signal.SIGCHLD, lambda *_: None)
    running: dict[int, int] = {}
    last = 0

    def say(message: dict[str, int], fds: tuple[int, ...] = ()) -> None:
        rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))] if fds else []
        engine.sendmsg([json.dumps(message).encode()], rights)

    say({"up": 1})
    poll = select.poll()
    poll.register(engine, select.POLLIN)
    poll.register(woken, select.POLLIN)
    while True:
        for ready, _ in poll.poll():
            if ready == woken:
                with contextlib.suppress(BlockingIOError):
                    os.read(woken, 4096)
                with contextlib.suppress(ChildProcessError):  # no child is left
                    while True:
                        pid, status = os.waitpid(-1, os.WNOHANG)
                        if pid == 0:
                            break
                        own.discard(str(pid))  # the relay's number may come again
                        if pid in running:  # else the relay, or what a command left
                            code = os.waitstatus_to_exitcode(status)
                            say({"id": running.pop(pid), "rc": code})
                if _alive() <= own:
                    say({"quiet": last})
                continue
            data, extra, _, _ = engine.recvmsg(
                4096, socket.CMSG_SPACE(4 * 4), socket.MSG_CMSG_CLOEXEC
            )
            if not data:
                return 0
            message = json.loads(data)
            if "family" in message:
                try:
                    with socket.socket(message["family"], socket.SOCK_STREAM) as made:
                        say({"id": message["id"]}, (made.fileno(),))
                except OSError as e:  # a kernel without IPv6
                    say({"id": message["id"], "errno": e.errno or errno.EINVAL})
                continue
            if _limits() != limits:
                # Any process may lower another's (``prlimit``), and no
                # command would start here again, or none as it should.
                sys.exit("a command changed what the space may use")
            last = max(last, message["id"])
            sent = array.array("i")
            sent.frombytes(extra[0][2])
            started = _start(list(sent))
            if started is not None:
                running[started] = message["id"]


if __name__ == "__main__":
    raise SystemExit(run(int(sys.argv[1])))
