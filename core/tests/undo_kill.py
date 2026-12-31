"""Kill the undo store at every step of its work, and see what is left (TD-5585).

Not a test by itself: ``python -m tests.undo_kill <scenario> <folder> [first] [stride]``.

For each number *n* a child sets up a project with a history, then does one
piece of work and kills itself (``kill -9``) just before the *n*-th call that
the undo modules make into C: each write, rename, link and SQL statement. A
second child opens what is left, as the next start of the app would, and
checks it. Counting on until the work ends by itself covers every step.
"""

from __future__ import annotations

import hashlib
import json
import os
import pickle
import shutil
import signal
import sqlite3
import sys
import threading
import time
import traceback
import zlib
from collections.abc import Callable
from functools import partial
from pathlib import Path
from types import FrameType

from tests.undo_kit import Project, Snapshot
from tstd import undo_big, undo_clone, undo_pack
from tstd.undo_scan import HALF
from tstd.undo_store import close_all

FILES = 12
BIG = 40_000


def prepare() -> None:
    """Small sizes, so that every path of the code is walked with a few files."""
    undo_big.BIG_BYTES = 30_000
    undo_clone._CHUNK = 15_000
    undo_big.room_for = lambda folder, size: True
    undo_pack.BATCH_BYTES = 4_000
    undo_pack.SEGMENT_BYTES = 9_000


def fill(p: Project) -> None:
    for i in range(FILES):
        p.write(f"src/{i % 3}/f{i}.txt", os.urandom(500).hex())
    p.write("film.mp4", os.urandom(BIG))
    p.write("clip.mp4", os.urandom(BIG))
    (p.top / "link").symlink_to("src/0/f0.txt")
    (p.top / "empty").mkdir()
    blob = b"blob 9\0an object"
    oid = hashlib.sha1(blob).hexdigest()
    pack = b"a pack" + hashlib.sha1(b"a pack").digest()
    for path, content in {
        "HEAD": b"ref: refs/heads/main\n",
        "refs/heads/main": b"1" * 40 + b"\n",
        f"objects/{oid[:2]}/{oid[2:]}": zlib.compress(blob),
        "objects/pack/pack-1.pack": pack,
        "index": b"the index",
    }.items():
        p.write(f".git/{path}", content)


def ruin(p: Project) -> None:
    """What a bad command does: deletes, moves, writes over, makes new, wipes ``.git``."""
    shutil.rmtree(p.top / "src/0")
    os.rename(p.top / "src/1", p.top / "moved")
    for i in (2, 5):
        p.write(f"src/2/f{i}.txt", os.urandom(400).hex())
    p.write("new/deep/n.txt", os.urandom(300).hex())
    (p.top / "film.mp4").unlink()
    os.rename(p.top / "clip.mp4", p.top / "clip2.mp4")
    p.write("other.mp4", os.urandom(BIG))
    (p.top / "link").unlink()
    (p.top / "empty").rmdir()
    shutil.rmtree(p.top / ".git")


class State:
    """What the second child has to know: the points before the kill, and how things were then."""

    def __init__(self) -> None:
        self.points: list[tuple[int, Snapshot]] = []
        self.to = 0
        self.paths: list[str] = []


def set_up(p: Project, state: State, scenario: str) -> None:
    fill(p)
    if scenario == "first":
        return
    state.points.append((p.turn(), p.snapshot(git=True)))
    assert p.store.room.copier.settle(30)
    if scenario == "copy":
        p.write("film.mp4", os.urandom(BIG))  # the look below links it, then it is copied
        return
    if scenario == "call":
        return
    state.points.append((p.call(lambda: ruin(p)), p.snapshot(git=True)))
    assert p.store.room.copier.settle(30)
    state.to = state.points[0][0]
    state.paths = [c.path for c in p.changed(state.to, state.points[1][0])]
    if scenario == "free":
        for i in range(4):
            state.points.append((p.call(partial(work, p, i)), p.snapshot(git=True)))
        assert p.store._index is not None
        p.store._index.db.execute(
            "update points set at = at - 40 * 86400 where id <= ?", (state.points[2][0],)
        )
        state.points = state.points[3:]


def work(p: Project, i: int) -> None:
    p.write(f"src/2/f{2 + 3 * (i % 3)}.txt", os.urandom(450).hex())
    p.write(f"more/{i}", os.urandom(800).hex())


def do(p: Project, state: State, scenario: str) -> None:
    if scenario in ("first", "copy"):
        p.turn()
        p.store.room.copier.settle(30)
    elif scenario == "call":
        p.call(lambda: ruin(p))
        p.store.room.copier.settle(30)
    elif scenario == "back":
        p.store.put_back("A", 99, state.to, state.paths, git=[""])
    elif scenario == "free":
        p.store.free_up(30)


def same(a: Snapshot, b: Snapshot, what: str) -> None:
    differ = {k: (a.get(k), b.get(k)) for k in {*a, *b} if a.get(k) != b.get(k)}
    assert not differ, f"{what}: {str(differ)[:1500]}"


def check(p: Project, state: State, scenario: str) -> None:
    """The next start of the app: everything from before the kill is there, and undo works on."""
    now = {k: v for k, v in p.snapshot(git=True).items() if HALF.decode() not in k}
    if scenario == "back":
        done = p.store.put_back("A", 100, state.to, state.paths, git=[""])
        assert not done.not_done, done.not_done
        same(p.snapshot(git=True), state.points[0][1], "not all came back")
        by = {c.by for c in p.changed(state.points[1][0], done.after or 0)}
        assert by <= {"this"}, by
        done = p.store.put_back("A", 101, done.before, state.paths, git=[""])
        # An object that came back stays: it does no harm, and git tidies it up.
        after, wanted = (
            {k: v for k, v in s.items() if ".git/objects/" not in k}
            for s in (p.snapshot(git=True), now)
        )
        same(after, wanted, "the way back is not what it was")
        now = p.snapshot(git=True)
    end = p.turn()
    same(p.snapshot(git=True), now, "a look changed the project")
    assert not [n for n in p.top.rglob(HALF.decode() + "*")], "a half file is left"
    for point, was in state.points:
        for path in {*was, *now}:
            if was.get(path, ("",))[0] == "file" and "/objects/" not in path:
                assert p.store.read(point, path) == was[path][2], (path, "is lost")
        differ = {
            path
            for path in {*was, *now}
            if ".git" not in path
            and was.get(path) != now.get(path)
            and "folder" not in (was.get(path, ("",))[0], now.get(path, ("",))[0])
        }
        assert differ == {c.path for c in p.changed(point, end)}, "the list of changes is wrong"
    for point, was in reversed(state.points):
        paths = [c.path for c in p.changed(point, p.turn())]
        p.store.put_back("A", 200, point, paths, git=[""])
        files = {k: v for k, v in p.snapshot(git=True).items() if v[0] != "folder"}
        same(files, {k: v for k, v in was.items() if v[0] != "folder"}, "put back wrongly")
    assert p.store.room.copier.settle(30)
    p.store.free_up(30)
    tidy(p)


def tidy(p: Project) -> None:
    """Nothing lies in the pack that nothing names, and both databases are whole."""
    folder = p.store.room.folder / "packs" / p.store._pack
    index = p.store.room.index_folder(p.store.key) / "index.db"
    close_all(p.data)
    ends = {}
    for path in (folder / "pack.db", index):
        db = sqlite3.connect(path)
        assert db.execute("pragma integrity_check").fetchone() == ("ok",)
        if path.name == "pack.db":
            ends = dict(db.execute("select seg, max(at + len) from small group by seg"))
            files = {str(n) for (n,) in db.execute("select file from big")}
        db.close()
    sizes = {int(f.name): f.stat().st_size for f in (folder / "small").iterdir()}
    assert sizes == ends, (sizes, ends)
    assert {f.name for f in (folder / "big").iterdir()} == files


def armed(n: int) -> list[int]:
    """Kill this process just before the *n*-th call out of the undo modules from now on."""
    count = [0]

    def step(frame: FrameType, event: str, arg: object) -> None:
        if event == "c_call" and "/undo_" in frame.f_code.co_filename.replace("\\", "/"):
            if "/tests/" in frame.f_code.co_filename:
                return
            count[0] += 1
            if count[0] == n:
                os.kill(os.getpid(), signal.SIGKILL)

    threading.setprofile(step)
    sys.setprofile(step)
    return count


def child(do_it: Callable[[], None], log: Path) -> int:
    """Run *do_it* in a fork; how it ended. What it raised is written to *log*."""
    pid = os.fork()
    if pid:
        return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    code = 1
    try:
        do_it()
        code = 0
    except BaseException:
        log.write_text(traceback.format_exc())
    finally:
        os._exit(code)


def one(scenario: str, base: Path, n: int) -> bool:
    """One kill and its check; True when the work ended before the *n*-th call."""
    state_file = base / "state"

    def first() -> None:
        p, state = Project(base), State()
        set_up(p, state, scenario)
        state_file.write_bytes(pickle.dumps(state))
        armed(n)
        do(p, state, scenario)
        sys.setprofile(None)
        threading.setprofile(None)
        close_all(p.data)

    ended = child(first, base / "log")
    if ended not in (0, -signal.SIGKILL):
        raise AssertionError(f"{scenario} {n}: {(base / 'log').read_text()}")

    def second() -> None:
        check(Project(base), pickle.loads(state_file.read_bytes()), scenario)

    if child(second, base / "log") != 0:
        raise AssertionError(f"{scenario} killed at {n}: {(base / 'log').read_text()}")
    return ended == 0


def main(scenario: str, folder: str, first: int = 1, stride: int = 1, most: int = 10**9) -> None:
    prepare()
    began, n, kills = time.time(), first, 0
    while kills < most:
        base = Path(folder) / f"{scenario}-{n}"
        base.mkdir(parents=True)
        over = one(scenario, base, n)
        shutil.rmtree(base)
        if over:
            break
        kills += 1
        n += stride
    print(
        json.dumps(
            {
                "scenario": scenario,
                "kills": kills,
                "first": first,
                "stride": stride,
                "last": n,
                "seconds": round(time.time() - began),
            }
        )
    )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], *map(int, sys.argv[3:]))
