"""git that runs on the computer keeps to the project (TD-5592).

A program in a chat's closed-off space may write to ``.git``, or no commit would be possible
in there. So it can put a link where git writes: ``logs/HEAD``, ``COMMIT_EDITMSG``, ``index``,
a folder of ``refs`` or ``objects``. git follows it, and git that runs outside may write
anywhere: a commit message in the start file of a shell is a command that runs there. To look
for links first is no help, since a program in the background swaps them in a loop.

So git outside has walls of its own. The project and its git are writable, the rest of the
computer is read-only, and git's settings, its hooks and the steering files are shut as in the
space. Whatever a link leads git to, the program that made the link could have written itself.
Unlike in the space the network is the computer's, and where a command needs the person's keys
it can read them; one that keeps texts in the project can't, or a link would bring a key in.

Two ways lead here. The app's own git takes :func:`in_front`, by way of ``git_command``. For a
command of the agent that runs outside, :func:`shim_folder` makes a small ``git`` that stands
first on its ``PATH``, so it also holds for git in a script.

Only places that a program in the space can't move are mounted: the project's own folder and
what is shut in there. A path below it could be a link by the time it is mounted.
"""

from __future__ import annotations

import atexit
import contextlib
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .git_shim import SHIM
from .git_walls import above, common_folder, git_walls

What = Literal["usual", "files", "settings", "worktree"]

#: Commands that write files of the project, and so may replace a steering file.
FILES = frozenset(
    "am apply checkout checkout-index cherry-pick clean merge mv pull rebase reset restore "  # noqa: SIM905
    "revert rm sparse-checkout stash submodule switch".split()
)
#: Commands that write git's settings, and nothing with a text of somebody's. None may do
#: both: a file of the project could be led to where the settings are.
SETTINGS = frozenset({"branch", "remote"})
#: Commands that write nothing where a program in a space can put a link. ``config`` writes to
#: a file that is shut in there.
NO_WALLS = frozenset("config credential help ls-remote rev-parse var version".split())  # noqa: SIM905
#: Commands that make a repository where there is none.
NEW = frozenset({"clone", "init"})
#: Commands that keep the text of a file in the project's git, and need no key for it.
KEEPS = frozenset(
    "add am apply cherry-pick commit hash-object merge notes rebase revert stash tag "  # noqa: SIM905
    "update-index".split()
)
#: Options before the command that take the next word with them.
VALUED = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"})
#: Options of ``clone``, ``init`` and ``worktree add`` that do.
NEW_VALUED = frozenset(
    "-b -B -c -j -o -u --branch --bundle-uri --config --depth --filter --initial-branch --jobs "  # noqa: SIM905
    "--object-format --origin --reason --ref-format --reference --reference-if-able --revision "
    "--separate-git-dir --server-option --shallow-exclude --shallow-since --template "
    "--upload-pack".split()
)

#: Where a space is or was open, also before a restart: what a program left there stays. The
#: folders as the app calls them and as they are, and the git folders of their repositories.
_projects: set[Path] = set()
_shared: set[Path] = set()
_LIST = ".projects.json"

_MET = re.compile(r"Read-only file system|Device or resource busy")
_NOTE = (
    "git on this computer can change this project and the repositories it pushes to, nothing "
    "else, and keeps its settings and hooks for git config, git remote and git push -u. For a "
    "file elsewhere let git print it and use > or tee"
)


def load(box: Path) -> None:
    """The projects that had a space on this computer; *box* is where spaces keep things."""
    with contextlib.suppress(OSError, ValueError):
        for name in json.loads((box / _LIST).read_text(encoding="utf-8")):
            _add(Path(name))


def opens(box: Path, project: str | Path) -> None:
    """A space opens for *project*: from now on git outside has walls there. Blocking.

    Raises:
        OSError: It can't be written down.
    """
    if not _add(Path(os.path.abspath(project))):
        return
    box.mkdir(mode=0o700, parents=True, exist_ok=True)
    names = sorted(str(path) for path in _projects if path.is_dir())
    _write(box / _LIST, json.dumps(names, indent=1).encode(), 0o600)


def _add(project: Path) -> bool:
    if project in _projects or not project.is_dir():
        return False
    _projects.update({project, project.resolve()})
    common = common_folder(above(project.resolve()) or project)
    if common is not None:
        _shared.add(common)
    return True


def has_walls(folder: str | Path) -> bool:
    """Whether git outside has walls in *folder*: a space is or was open where it works."""
    if not _projects:
        return False
    raw = Path(os.path.abspath(folder))
    real = Path(folder).resolve()
    for candidate in (raw, real):
        if any(candidate.is_relative_to(p) or p.is_relative_to(candidate) for p in _projects):
            return True
        top = above(candidate)
        if top is not None and common_folder(top) in _shared:
            return True
    return False


def walled_root(folder: str | Path) -> Path | None:
    """The walled project root containing *folder* lexically, if any (W5B-1)."""
    if not _projects:
        return None
    raw = Path(os.path.abspath(folder))
    matches = [p for p in _projects if raw.is_relative_to(p)]
    return max(matches, key=lambda p: len(p.parts)) if matches else None


def note(command: str, workspace: str, said: str) -> str:
    """What the agent is told when git met the walls in *command*, which *said* that."""
    met = _MET.search(said) and re.search(r"\bgit\b", command) and has_walls(workspace)
    return _NOTE if met else ""


# ── The walls ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Mounts:
    """bubblewrap's arguments for one checkout: what is open, and what is shut in it again."""

    open: tuple[str, ...]
    steering: tuple[str, ...] = ()
    settings: tuple[str, ...] = ()
    #: Hooks and internal git plumbing that stay shut even for ``settings`` commands.
    always_shut: tuple[str, ...] = ()
    #: The folder with the private parts of the copies.
    copies: tuple[str, ...] = ()

    def for_command(self, what: What) -> list[str]:
        """No more than a command of that kind needs."""
        return [
            *self.open,
            *(() if what == "files" else self.steering),
            *(() if what == "settings" else self.settings),
            *self.always_shut,
            *(() if what == "worktree" else self.copies),
        ]


def _kind(name: str, args: Sequence[str]) -> What:
    if name in FILES:
        return "files"
    if name in SETTINGS or (name == "push" and {"-u", "--set-upstream"} & {*args}):
        return "settings"
    return "worktree" if name == "worktree" else "usual"


def _shut(paths: Sequence[Path]) -> tuple[str, ...]:
    """Read-only whenever present at the moment git starts."""
    return tuple(word for path in paths for word in ("--ro-bind-try", str(path), str(path)))


def _open(paths: Sequence[Path]) -> tuple[str, ...]:
    return tuple(word for path in paths for word in ("--bind", str(path), str(path)))


def _mounts(top: Path) -> _Mounts:
    """What git may write to for the checkout at *top*."""
    from ..shell_sandbox import GUARDED_NAMES  # shell_sandbox imports this package

    # A chat may work in a folder of the repository, with steering files of its own.
    folders = (top, *sorted(p for p in _projects if p != top and p.is_relative_to(top)))
    names = [name for name in GUARDED_NAMES if name != ".git"]
    steering = _shut([(folder / name).resolve() for folder in folders for name in names])
    walls = git_walls(top)
    if walls is not None:
        modules = _modules(top / ".git" / "modules")
        copies = [path for path in walls.shut if path.name == "worktrees"]
        config_files = [path for path in walls.shut if path.name in _SETTINGS_FILES]
        always_shut = [
            path for path in walls.shut if path not in copies and path not in config_files
        ]
        return _Mounts(
            open=_open([top, *walls.open, *modules]),
            steering=steering,
            settings=_shut(config_files) + _shut([m / "config" for m in modules]),
            always_shut=_shut(always_shut) + _shut([m / "hooks" for m in modules]),
            copies=_shut(copies),
        )
    git = common_folder(top)
    if git is None or top in _projects:
        # In a space all of it is shut, for a reason of :mod:`.git_walls`.
        return _Mounts(_open([top]), steering, _shut([top / ".git"]) if git else ())
    return _Mounts(
        _open([top, git]),
        steering,
        settings=_shut([git / "config"]),
        always_shut=_shut([git / "hooks"]),
    )


_SETTINGS_FILES = frozenset({"config", "config.worktree"})


def _modules(folder: Path) -> list[Path]:
    """The submodules that are set up. A program in a space can't write in *folder*."""
    found: list[Path] = []
    with contextlib.suppress(OSError):
        for path in sorted(folder.iterdir()):
            if (path / "HEAD").is_file() and (path / "config").is_file():
                found += [path, *_modules(path / "modules")]
            elif path.is_dir() and not path.is_symlink():
                found += _modules(path)  # a name with a slash in it
    return found


def _around(keys: bool, top: Path, own: Path) -> tuple[list[str], list[str]]:
    """What goes in front of the project's mounts, and what goes behind them.

    /tmp is read-only, since a link could lead there. What git or a hook needs a file for goes
    to memory of its own.
    """
    argv = [shutil.which("bwrap") or "bwrap", "--ro-bind", "/", "/"]
    before, behind = list[str](), list[str]()
    if keys:
        argv += ["--dev-bind", "/dev", "/dev", "--tmpfs", "/dev/shm", "--tmpfs", "/dev/pts"]
        before = _ssh_settings(own)
    else:
        argv += ["--dev", "/dev"]
        from ..shell_sandbox import SandboxSection, hidden_paths

        for path in hidden_paths(SandboxSection()):
            mask = ["--tmpfs", str(path)] if path.is_dir() else ["--ro-bind", os.devnull, str(path)]
            if path != top and path.is_relative_to(top):
                behind += mask
            else:
                before += mask
    return [*argv, "--setenv", "TMPDIR", "/dev/shm", *_INSIDE, *before], behind


#: Tells the small ``git`` that it is behind the walls: one bubblewrap can't open in another.
_INSIDE = ("--setenv", "TST_DESK_GIT_WALLS", "1")
_SSH_SETTINGS = Path("/etc/ssh/ssh_config")


def _ssh_settings(own: Path) -> list[str]:
    """The computer's own ssh settings, as files of this user's.

    ssh takes no file that another one includes if it is somebody else's but root's, and
    behind these walls root is nobody: no push over ssh would work.
    """
    argv: list[str] = []
    seen, todo = set[Path](), [_SSH_SETTINGS]
    while todo:
        with contextlib.suppress(OSError):
            text = (part := todo.pop().resolve()).read_bytes()
            if part in seen:
                continue
            seen.add(part)
            copy = own / f"ssh-{len(seen)}"
            _write(copy, text, 0o600)
            argv += ["--ro-bind", str(copy), str(part)]
            for line in os.fsdecode(text).splitlines():
                words = line.replace("=", " ", 1).split()
                if words and words[0].lower() == "include":
                    for word in words[1:]:
                        named = _SSH_SETTINGS.parent / word.strip('"')
                        todo += [Path(name) for name in sorted(glob.glob(str(named)))]
    return argv


def _write(path: Path, text: bytes, mode: int) -> None:
    """Make *path* say *text*, whole at every moment."""
    if not path.exists() or path.read_bytes() != text:
        new = path.with_name(f".{path.name}.{os.getpid()}")
        new.write_bytes(text)
        new.chmod(mode)
        new.replace(path)


_own: Path | None = None


def _private() -> Path:
    """A folder of this engine's for what its git needs beside the project."""
    global _own
    if _own is None or not _own.is_dir():
        _own = Path(tempfile.mkdtemp(prefix="tstd-git-"))
        atexit.register(shutil.rmtree, _own, True)
    return _own


def index_folder() -> str | None:
    """Where the app's throwaway indexes go, so that its git can write them; None: anywhere."""
    if not _projects:
        return None
    folder = _private() / "index"
    folder.mkdir(exist_ok=True)
    return str(folder)


# ── The app's own git ───────────────────────────────────────────────────────


def in_front(args: Sequence[str]) -> list[str]:
    """What goes in front of the app's own ``git`` with *args*; nothing where it needs no walls."""
    if not _projects:
        return []
    at = 0
    folder = Path.cwd()
    while at < len(args) and args[at].startswith("-"):
        if args[at] == "-C":
            folder = folder / args[at + 1]
        at += 2 if args[at] in VALUED else 1
    if at >= len(args) or args[at] in NO_WALLS:
        return []
    name, rest = args[at], args[at + 1 :]
    words = list(_words(rest))
    if name in NEW and words:
        # git makes the folder itself, so the one it goes in has to be open.
        folder = _there((folder / words[-1]).parent)
    if not (has_walls(os.path.abspath(folder)) or has_walls(folder)):
        return []
    top = _checkout(folder)
    keys = name not in KEEPS or (name in ("commit", "merge") and _signs(top))
    more: list[Path] = []
    if name == "worktree" and len(words) > 1:
        copy = Path(os.path.abspath(folder / words[1]))
        if not any(copy.is_relative_to(project) for project in _projects - {copy}):
            # git takes an empty folder that is there, and only one that is there can be
            # opened. To take a copy away, git needs the folder that it lies in.
            if words[0] == "add":
                copy.mkdir(parents=True, exist_ok=True)
            more = [copy.resolve() if words[0] == "add" else copy.parent.resolve()]
    return _prefix(top, _kind(name, rest), keys, more)


def hook_in_front(top: Path) -> list[str]:
    """What goes in front of a check of the repository at *top* that the app starts itself: it
    calls git, and its script may lie in the project."""
    return _prefix(_checkout(top), "usual", False, []) if has_walls(top) else []


def _prefix(top: Path, what: What, keys: bool, more: Sequence[Path]) -> list[str]:
    from . import current_status
    from .backend import Enforcement

    if current_status().enforcement is Enforcement.NONE:
        return []  # no space can open here, so nobody is in one
    (bwrap, *walls), behind = _around(keys, top, _private())
    mounts = [*_mounts(top).for_command(what), *_open(more)]
    if (index := index_folder()) is not None:
        mounts += _open([Path(index)])
    # The engine kills what stands in front, and git has to go with it.
    return [bwrap, "--die-with-parent", *walls, *mounts, *behind, "--"]


def _there(folder: Path) -> Path:
    """The nearest folder above that exists."""
    return next(p for p in (folder, *folder.parents) if p.is_dir())


def _checkout(folder: Path) -> Path:
    """What to open for git in *folder*: the project that it lies in, or its own repository."""
    said = Path(os.path.abspath(folder))
    real = said.resolve()
    for path in (said, real):
        # A folder of the project may be a link by now: that opens nothing it leads to.
        for project in sorted(_projects, key=lambda p: len(p.parts), reverse=True):
            if path.is_relative_to(project):
                project = project.resolve()
                return above(project) or project
    return above(real) or real


def _signs(top: Path) -> bool:
    """Whether commits there are signed, which needs a key."""
    from ..git_safe import git_command

    asked = subprocess.run(
        git_command("-C", str(top), "config", "--type=bool", "commit.gpgSign"),
        capture_output=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    return asked.stdout.strip() == b"true"


def _words(args: Sequence[str]) -> Iterator[str]:
    """What is no option among the arguments of ``clone``, ``init`` or ``worktree``."""
    rest = iter(args)
    for word in rest:
        if word in NEW_VALUED:
            next(rest, None)
        elif not word.startswith("-"):
            yield word


# ── git in a command of the agent that runs outside ─────────────────────────


def shim_folder(workspace: str, own: Path, caches: Path | None = None) -> Path | None:
    """A folder with a ``git`` in *own* that keeps to the project at *workspace*. Blocking.

    A program in a space can't reach *own*. *caches* is where package managers keep what they
    download in the space: a hook uses that too, since the home folder is read-only for it.
    None: there is no git here, or it needs no walls.

    Raises:
        OSError: It can't be made.
    """
    if not has_walls(workspace):
        return None
    git = shutil.which("git")
    if git is None:
        return None
    top = _checkout(Path(workspace))
    common = common_folder(top) or top / ".git"
    main = common.parent if common.name == ".git" else top
    own.mkdir(mode=0o700, parents=True, exist_ok=True)
    fill = {
        "git": shlex.quote(git),
        "top": shlex.quote(str(top)),
        "common": shlex.quote(str(common)),
        "caches": shlex.join(_caches(caches)) if caches is not None else "",
    }
    for name, words in (
        ("no_walls", NO_WALLS),
        ("files", FILES),
        ("settings", SETTINGS),
        ("keeps", KEEPS),
        ("new_valued", NEW_VALUED),
    ):
        fill[name] = "|".join(sorted(words))
    for name, keys in (("keys", True), ("no_keys", False)):
        walls, behind = _around(keys, top, own)
        fill[name], fill[f"{name}_behind"] = shlex.join(walls), shlex.join(behind)
    kinds: tuple[What, ...] = ("usual", "files", "settings", "worktree")
    for whose, checkout in (("own", top), ("main", main)):
        mounts = _mounts(checkout)
        for what in kinds:
            fill[f"{whose}_{what}"] = shlex.join(mounts.for_command(what))
    text = re.sub(r"@([a-z_]+)@", lambda found: fill[found[1]], SHIM)
    first = own / "bin"
    first.mkdir(exist_ok=True)
    _write(first / "git", os.fsencode(text), 0o700)
    return first


def _caches(folder: Path) -> Iterator[str]:
    from ..shell_sandbox import CACHES_AT
    from .space_folders import CACHE_ENV

    yield from ("--bind-try", str(folder), str(folder))
    for name, value in CACHE_ENV.items():
        yield from ("--setenv", name, value.replace(CACHES_AT, str(folder)))
