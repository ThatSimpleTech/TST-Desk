"""A run left alone that starts a server and tests it: each command has its own container."""

import asyncio

from wholejobs import WOKEN, Job, call, equal, holds, job, say, together, true, wait
from wholejobs.containers import PODMAN, calls, running
from wholejobs.jobs.alone import judged
from wholejobs.jobs.alone_cut import MET, _killed, _signed, _summary, _there

SERVER = """
import http.server, pathlib, socketserver
class Hello(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"hello")
    def log_message(self, *_): pass
s = socketserver.TCPServer(("127.0.0.1", 8123), Hello)
pathlib.Path("up").touch()
s.serve_forever()
"""
#: Asks the server, and then an address outside, which no container has a way to.
TEST = """
import socket, urllib.request
print("the server says", urllib.request.urlopen("http://127.0.0.1:8123", timeout=5).read())
try:
    socket.create_connection(("192.0.2.1", 80), 2)
except OSError as e:
    print("outside:", "shut" if e.errno == 101 else e)
"""
SERVE, LOOK = "python3 server.py", "sleep 1; python3 test.py"
#: How the test's answer begins and ends.
SAYS = "the server says b'hello'"


def _networks(j: Job) -> list[str]:
    """The network of each container, first to last."""
    runs = [args for args in calls(j.home) if args[0] == "run"]
    return [next(a for a in args if a.startswith("--network")) for args in runs]


def _servers(j: Job) -> list[str]:
    runs = [args for args in calls(j.home) if args[0] == "run" and args[-1] == SERVE]
    return [next(a for a in args if a.startswith("--name=")).partition("=")[2] for args in runs]


async def _none_left(j: Job) -> None:
    for _ in range(200):
        if not running(j.home):
            return
        await asyncio.sleep(0.1)
    equal(running(j.home), [], f"what still runs after {calls(j.home)}")


@job(
    "A run left alone starts a server and tests it: the test reaches the server, the outside "
    "stays shut, and nothing of it runs on once the run is over."
)
async def alone_server_and_test(j: Job) -> None:
    j.put("server.py", SERVER)
    j.put("test.py", TEST)
    j.model.when(judged, say("GREEN", asked=["Item: the server answers", "It answers."]))
    j.model.will(
        together(
            say(wait("the window shows the run")), call("shell", command=SERVE, background=True)
        ),
        call("shell", command=LOOK, asked="your other commands reach what it serves on localhost"),
        say("It answers.", asked=[SAYS, "outside: shut"]),
        say("Goal: met", asked="Goal: met"),
    )
    window = await _signed(j, "Serve hello", "the server answers", podman=PODMAN)
    card = await _summary(j, window)
    equal(card["reason"], MET, "its end")
    (server,) = _servers(j)
    equal(_networks(j), ["--network=none", f"--network=container:{server}"], "the networks")
    await _none_left(j)


@job(
    "Killed while a run left alone has a server running, the server is gone after the next start, "
    "and the agent starts it again.",
    may_swap=WOKEN,
)
async def alone_server_and_a_crash(j: Job) -> None:
    j.put("server.py", SERVER)
    j.put("test.py", TEST)
    j.model.when(judged, say("GREEN", asked=["Item: the server answers", "It answers."]))
    j.model.will(
        together(
            say(wait("the window shows the run")), call("shell", command=SERVE, background=True)
        ),
        say("Now the test ", wait("never"), "is lost."),
        call("shell", command=SERVE, background=True, asked="was ended by the restart"),
        call("shell", command=LOOK, asked="started background job"),
        say("It answers.", asked=[SAYS, "outside: shut"]),
        say("Goal: met", asked="Goal: met"),
    )
    window = await _signed(j, "Serve hello", "the server answers", podman=PODMAN)
    await window.sees("Now the test ")
    await _there(j, "up")
    (first,) = _servers(j)
    holds(" ".join(running(j.home)), first, "what runs before the crash")
    await _killed(j, window, "Now the test ", alone=True)
    card = await _summary(j, window)
    equal(card["reason"], MET, "its end")
    _, second = _servers(j)
    true(first != second, "the server has a container of its own again")
    said = ["--network=none", "--network=none", f"--network=container:{second}"]
    equal(_networks(j), said, "the networks")
    await _none_left(j)
