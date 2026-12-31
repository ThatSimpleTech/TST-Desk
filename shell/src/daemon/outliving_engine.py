"""A stand-in for `tstd` with the faces of TD-5603, for the host's tests.

usage: outliving_engine.py VERSION|- [--refuses-outlive] then what the host passes.

One engine per data folder, a port file with `outlive`, `hello_ack` with
`engine_version`, `list_sessions`, `list_jobs`, `drain` with `between_steps`,
`user_message` and `shutdown`. The test holds the other end in the data folder:
`work` is the number of busy chats, `waiting` of those that wait for their model
server, `step` exists while one is in the middle of a step, `late` becomes
`work` when the next `drain` arrives, `silent` exists while no question for the
chats is answered, and `heard` gets a line for each start, message and end. It
ends when that folder is gone.
"""

import base64, fcntl, hashlib, json, os, signal, socket, struct, sys, threading, time

version, args = sys.argv[1], sys.argv[2:]
if "--refuses-outlive" in args:
    args.remove("--refuses-outlive")
    if "--outlive" in args:
        sys.exit(2)
folder = args[args.index("--data-dir") + 1]
parent = int(args[args.index("--parent-pid") + 1]) if "--parent-pid" in args else None
outlive = "--outlive" in args
at = lambda name: os.path.join(folder, name)
connected = []
# The `drain`s that wait, and until when no turn begins after one.
draining, held_until = [], 0.0


def hear(what, **more):
    with open(at("heard"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"pid": os.getpid(), "what": what, **more}) + "\n")


def number(name):
    try:
        return int(open(at(name), encoding="utf-8").read() or 0)
    except (OSError, ValueError):
        return 0


def work():
    return number("work")


def end(why):
    try:
        os.remove(at("port.json"))
    except OSError:
        pass
    try:
        hear("end", why=why)
    finally:
        os._exit(0)


def watch_the_window():
    while True:
        time.sleep(0.05)
        if not os.path.isdir(folder):
            end("the test is over")
        try:
            if parent:
                os.kill(parent, 0)
        except OSError:
            if not outlive or (not connected and not work()):
                end("the window is gone")


def send(conn, message):
    data = json.dumps(message).encode()
    size = bytes([len(data)]) if len(data) < 126 else b"\x7e" + struct.pack("!H", len(data))
    conn.sendall(b"\x81" + size + data)


def read(conn, n):
    data = b""
    while len(data) < n:
        more = conn.recv(n - len(data))
        if not more:
            raise ConnectionError
        data += more
    return data


def messages(conn):
    while True:
        first, second = read(conn, 2)
        size = second & 0x7F
        if size == 126:
            size = struct.unpack("!H", read(conn, 2))[0]
        mask = read(conn, 4)
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(read(conn, size)))
        if first & 0x0F == 8:
            return
        if first & 0x0F == 1:
            yield json.loads(data)


def answer(conn, message):
    global held_until
    kind = message["type"]
    if kind == "hello":
        ack = {"type": "hello_ack"}
        send(conn, ack if version == "-" else {**ack, "engine_version": version})
        return
    hear(kind, **{k: v for k, v in message.items() if k != "type"})
    if kind == "list_sessions" and not os.path.exists(at("silent")):
        waits = [{"busy": True, "waiting_for_server": True}] * number("waiting")
        send(conn, {"type": "session_list", "sessions": [{"busy": True}] * work() + waits})
    elif kind == "list_jobs":
        jobs = json.load(open(at("jobs"), encoding="utf-8")) if os.path.exists(at("jobs")) else []
        send(conn, {"type": "job_list", "jobs": jobs})
    elif kind == "drain":
        # Only an engine with a version stops between two steps.
        stops = message.get("between_steps") and version != "-"
        busy = lambda: os.path.exists(at("step")) if stops else work() > 0
        until = time.monotonic() + message["timeout_s"]
        draining.append(until)
        if os.path.exists(at("late")):
            os.replace(at("late"), at("work"))
        while busy() and time.monotonic() < until:
            time.sleep(0.02)
        draining.remove(until)
        held_until = time.monotonic() + message["hold_s"]
        send(conn, {"type": "drain_result", "running": ["a chat"] if busy() else []})
    elif kind == "user_message":
        held = draining or time.monotonic() < held_until
        send(conn, {"type": "error", "code": "daemon_draining"} if held else {"type": "taken"})
    elif kind == "shutdown":
        if message.get("stop_work"):
            open(at("work"), "w").close()
        end("shutdown")


def serve(conn):
    head = b""
    while b"\r\n\r\n" not in head:
        head += conn.recv(4096)
    key = next(l.split(b":", 1)[1].strip() for l in head.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key:"))
    accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
    conn.sendall(b"HTTP/1.1 101 x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
    connected.append(conn)
    try:
        for message in messages(conn):
            answer(conn, message)
    except OSError:
        pass
    connected.remove(conn)


signal.signal(signal.SIGTERM, lambda *_: end("SIGTERM"))
lock = open(at("tstd.lock"), "a")
for _ in range(100):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        break
    except OSError:
        time.sleep(0.1)
else:
    sys.exit(1)
threading.Thread(target=watch_the_window, daemon=True).start()
server = socket.socket()
server.bind(("127.0.0.1", 0))
server.listen(8)
hear("start", outlive=outlive)
said = {"port": server.getsockname()[1], "token": "t", "pid": os.getpid()}
with open(at("port.tmp"), "w", encoding="utf-8") as fh:
    json.dump({**said, "outlive": True} if outlive else said, fh)
os.replace(at("port.tmp"), at("port.json"))
while True:
    threading.Thread(target=serve, args=(server.accept()[0],), daemon=True).start()
