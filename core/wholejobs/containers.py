"""A stand-in for Podman whose containers outlive the ``podman run`` that started them.

``jobs/alone.py`` has a simpler one, which only runs the command. This one is as Podman is
where TST Desk counts on it: a killed ``podman run`` leaves its container running, ``rm``
refuses one whose network another still uses, and a container without a network, or in the
network of another, cannot reach this computer. That last part needs Linux with user
namespaces; elsewhere every container has the computer's network.

Each call is written to ``podman.txt`` beside its containers, as in ``alone.py``.
"""

import json
from pathlib import Path

PODMAN = r"""#!/usr/bin/python3
import json, os, signal, subprocess, sys, time

HERE = os.path.expanduser("~/podman")
os.makedirs(HERE, exist_ok=True)
args = sys.argv[1:]


def known():
    found = {}
    for name in sorted(os.listdir(HERE)):
        if name.startswith("tst-desk-"):
            with open(os.path.join(HERE, name)) as f:
                found[name] = json.load(f)
    return found


def write(name, row):
    with open(os.path.join(HERE, "." + name), "w") as f:
        json.dump(row, f)
    os.rename(os.path.join(HERE, "." + name), os.path.join(HERE, name))


def used(name):
    return [n for n, row in known().items() if row["joined"] == name]


def end(name):
    pid = known()[name]["pid"]
    if pid <= 1:  # kept, or not up yet; 0 would be the group of whoever asks
        return
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def remove(name):
    if used(name):
        sys.exit("Error: container %s has dependent containers which must be removed" % name)
    try:
        os.unlink(os.path.join(HERE, name))
    except FileNotFoundError:
        pass


if args[0] == "info":
    print("true v2 systemd")
    sys.exit()
with open(os.path.expanduser("~/podman.txt"), "a") as f:
    f.write(json.dumps(args) + "\n")
if args[0] != "run":
    name = args[-1]
    if name not in known():
        sys.exit(0 if "--ignore" in args else "Error: no such container " + name)
    if args[0] == "container":
        print("true" if known()[name]["pid"] else "false")
    elif args[0] == "kill":
        end(name)
    elif used(name):
        remove(name)
    else:
        end(name)
        remove(name)
    sys.exit()

at = args.index("--workdir")
options, inner = args[:at], args[at + 3 :]
given = dict(o.split("=", 1) for o in options if o.startswith("--") and "=" in o)
name, network = given["--name"], given.get("--network", "")
joined = network.partition("container:")[2] or None
if joined and not known().get(joined, {}).get("pid"):
    sys.stderr.write("Error: no container with the name " + joined + "\n")
    sys.exit(125)
os.chdir(options[options.index("--mount") + 1].split("src=")[1].split(",dst=")[0])
own = ["unshare", "--user", "--map-root-user", "--net"]
try:
    walls = subprocess.run([*own, "true"], capture_output=True).returncode == 0
except OSError:
    walls = False
if walls and network == "none":
    inner = [*own, "sh", "-c", 'ip link set lo up; exec "$@"', "sh", *inner]
elif walls and joined:
    into = ["nsenter", "--preserve-credentials", "--user", "--net", "--target"]
    inner = [*into, str(known()[joined]["pid"]), "--", *inner]

# The container's own keeper stays when this program is killed.
said, says = os.pipe()
if os.fork() == 0:
    os.setsid()
    time.sleep(float(os.environ.get("SLOW_PODMAN", "0")))
    write(name, {"pid": 0, "joined": joined})
    child = subprocess.Popen(inner, start_new_session=True)
    write(name, {"pid": child.pid, "joined": joined})
    code = child.wait()
    try:
        if name in known():
            write(name, {"pid": 0, "joined": joined})
            remove(name)
    except SystemExit:
        pass  # another still uses its network
    os.write(says, b"%d" % (code % 256))
    os._exit(0)
os.close(says)
sys.exit(int(os.read(said, 9) or b"125"))
"""


def calls(home: Path) -> list[list[str]]:
    """What the stand-in was called with, first to last."""
    lines = (home / "podman.txt").read_text().splitlines() if (home / "podman.txt").exists() else []
    return [json.loads(line) for line in lines]


def running(home: Path) -> list[str]:
    """The containers that are there now, running or kept."""
    folder = home / "podman"
    return (
        [p.name for p in folder.iterdir() if p.name.startswith("tst-")] if folder.is_dir() else []
    )
