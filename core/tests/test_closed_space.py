"""Commands in a closed-off space, in a real engine with a window (TD-5592)."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import urllib.request
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.free_chats import Desk, cards, desk, ended, lines
from tests.machine_helpers import ask, eventually
from tests.test_asks_at_end import Scripted, answer, call, codes, listed, results, run, say
from tests.test_shell_sandbox import needs_bwrap
from tstd import closed_space_setting
from tstd.autonomy import Boundary, DecisionClass, DecisionClassifier, DecisionRequest
from tstd.browser import ChromeBrowser, MockBrowserDriver, chrome
from tstd.browser.address import own_port, with_port
from tstd.browser.chrome_find import find_browser
from tstd.sandbox import BackendStatus, Enforcement
from tstd.session import Session
from tstd.tools.browser import browser_navigate
from tstd.tools.browser_check import browser_check

__all__ = ["lines"]

pytestmark = [pytest.mark.usefixtures("lines"), needs_bwrap]


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """The project, and beside it a place that a command there must not write to."""
    made = tmp_path / "project"
    made.mkdir()
    return made


@pytest.fixture
def away(tmp_path: Path) -> Path:
    """A folder of the person's: not under /tmp, which a space has its own of."""
    import shutil
    import tempfile

    made = Path(tempfile.mkdtemp(prefix="tst-away-", dir="/var/tmp"))
    yield made  # type: ignore[misc]
    shutil.rmtree(made, ignore_errors=True)


async def switch(d: Desk, **fields: Any) -> dict[str, Any]:
    return await ask(d.ws, {"type": "set_closed_space", **fields}, "setup_state")


@asynccontextmanager
async def closed(
    data: Path, folder: Path, model: Scripted, permissions: str | None = None
) -> AsyncIterator[tuple[Desk, Session]]:
    """An engine with the switch on, and a chat in *folder*."""
    async with desk(data, model) as d:
        told = await switch(d, enabled=True)
        assert (told["type"], told["closed_space"]) == ("setup_state", True), told
        chat = await d.chat(folder)
        if permissions is not None:
            await d.set(chat, permissions)
        yield d, chat


async def turn(chat: Session, message: str = "Go.") -> list[str]:
    """The results of the calls that a message brings."""
    before = len(results(chat))
    turns = sum(e.type == "turn_complete" for e in chat.event_log.all_events)
    await chat.add_user_message(message)
    await ended(chat, turns + 1)
    return [r.output for r in results(chat)[before:]]


def outside(command: str) -> Any:
    return call("shell", command=command, outside=True)


# ── The switch ──────────────────────────────────────────────────────────


async def test_it_is_off_until_it_is_turned_on(tmp_path: Path, folder: Path) -> None:
    async with desk(tmp_path / "data", Scripted(run("touch one.txt"))) as d:
        chat = await d.chat(folder)
        assert chat.boundary_config.sandbox.enabled is False
        await chat.add_user_message("Go.")
        await eventually(lambda: chat.state == "awaiting_approval")
        [card] = cards(chat)
        assert card.sandbox is not None and card.sandbox.outside
        await chat.stop_turn()
        await ended(chat)


async def test_turning_it_on_changes_three_lines_and_writes_the_list(
    tmp_path: Path, folder: Path
) -> None:
    theirs = "# mine\nsandbox:\n  default: 'off' # why\n  hidden_paths: [~/secret]\n"
    async with desk(tmp_path / "data", Scripted()) as d:
        path = d.daemon.config_path
        path.write_text(theirs, encoding="utf-8")
        before = await switch(d)
        assert (before["closed_space"], before["closed_space_missing"]) == (False, "")
        assert before["closed_space_websites"] == list(closed_space_setting.WEBSITES)
        assert path.read_text(encoding="utf-8") == theirs
        told = await switch(d, enabled=True)
        assert told["closed_space"] is True
        now = path.read_text(encoding="utf-8")
        said = yaml.safe_load(now)
        assert said["sandbox"] == {
            "default": "on",
            "hidden_paths": ["~/secret"],
            "network": "allowlist",
            "auto_allow": True,
        }
        assert said["closed_space"] == {"websites": list(closed_space_setting.WEBSITES)}
        assert "# mine" in now and "# why" in now
        told = await switch(d, websites=["PyPI.org", "my.registry:4873"])
        assert told["closed_space_websites"] == ["pypi.org", "my.registry:4873"]
        told = await switch(d, enabled=False)
        assert (told["closed_space"], len(told["closed_space_websites"])) == (False, 2)
        told = await switch(d, enabled=True)
        assert told["closed_space_websites"] == ["pypi.org", "my.registry:4873"]


async def test_who_had_the_sandbox_on_gets_no_websites_by_an_update(
    tmp_path: Path, folder: Path
) -> None:
    async with desk(tmp_path / "data", Scripted()) as d:
        theirs = "sandbox:\n  default: 'on'\n  network: allowlist\n"
        d.daemon.config_path.write_text(theirs, encoding="utf-8")
        told = await switch(d)
        assert (told["closed_space"], told["closed_space_websites"]) == (True, [])
        chat = await d.chat(folder)
        assert chat.boundary_config.sandbox.network == "allowlist"
        assert chat.space_websites == ()


@pytest.mark.parametrize("name", ["https://pypi.org/simple", "two names", "*.org", ""])
async def test_only_a_name_is_a_website(tmp_path: Path, folder: Path, name: str) -> None:
    async with desk(tmp_path / "data", Scripted()) as d:
        told = await switch(d, websites=[name])
        assert (
            told["type"] == "error" and "is not a website's name, as in pypi.org" in told["message"]
        )


@pytest.mark.parametrize(
    ("platform", "status", "why"),
    [
        ("darwin", None, "This works on Linux only so far."),
        ("win32", None, "This works on Linux only so far."),
        (
            "linux",
            BackendStatus(
                "bwrap",
                Enforcement.NONE,
                unavailable="bubblewrap is not installed; install it (apt install bubblewrap / "
                "dnf install bubblewrap) or turn the closed-off space off (sandbox.enabled, or "
                "sandbox.default)",
            ),
            "Not possible on this computer: bubblewrap is not installed; install it (apt install "
            "bubblewrap / dnf install bubblewrap).",
        ),
        (
            "linux",
            BackendStatus("bwrap", Enforcement.PARTIAL, gaps=(("network", "it has one"),)),
            "Not possible on this computer: its walls would have gaps (it has one).",
        ),
    ],
)
async def test_where_it_cannot_work_it_says_why_and_stays_off(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    status: BackendStatus | None,
    why: str,
) -> None:
    status = status or BackendStatus("none", Enforcement.NONE, unavailable="needs Linux")
    async with desk(tmp_path / "data", Scripted()) as d:
        with monkeypatch.context() as here:
            here.setattr("tstd.daemon.sandbox_status", lambda: status)
            here.setattr("tstd.daemon.sandbox_reprobe", lambda: status)
            here.setattr(closed_space_setting.sys, "platform", platform)
            told = await switch(d)
            assert (told["closed_space"], told["closed_space_missing"]) == (False, why)
            told = await switch(d, enabled=True)
            assert (told["type"], told["message"]) == ("error", why)


# ── What asks ───────────────────────────────────────────────────────────


async def test_work_in_the_project_does_not_ask(tmp_path: Path, folder: Path, away: Path) -> None:
    model = Scripted(
        run("echo a > a.txt && echo b > /tmp/b.txt"),
        run("cat /tmp/b.txt; echo c 2>&1 > " + str(away / "c.txt")),
    )
    async with closed(tmp_path / "data", folder, model) as (_, chat):
        first, second = await turn(chat)
        assert "exit code: 0" in first and (folder / "a.txt").read_text() == "a\n"
        assert "ran in the closed-off space" in first
        assert "\nb\n" in second and "Read-only file system" in second
        assert os.listdir(away) == [] and cards(chat) == []


def asks_always(project: Path, command: str, in_space: bool) -> bool:
    """Whether the class of *command* is the one that no setting lets through."""
    request = DecisionRequest(
        tool_name="shell",
        arguments={"command": command},
        is_mutation=True,
        side_effect_class="ask",
        in_space=in_space,
    )
    judge = DecisionClassifier(Boundary(workspace_root=project))
    return judge.classify(request).decision_class is DecisionClass.C


@pytest.mark.parametrize(
    ("command", "inside", "outside"),
    [
        ("mkdir -p /tmp/b && cp -r src /tmp/b", False, True),
        ("rm -rf /tmp/b", False, True),
        ("echo x > ../other/f", False, True),
        ("echo x >> ~/.bashrc", False, True),
        ("echo x > .git/hooks/pre-commit", False, True),
        ("echo x > AGENTS.md", False, True),
        ("rm -rf .tst", False, True),
        ("sudo ls", False, True),
        ("cat ~/.ssh/id_rsa", False, True),
        ("rm -rf node_modules", False, False),
        # What no wall holds.
        ("rm -rf .", True, True),
        ("rm -rf /", True, True),
        ("rm -rf ~", True, True),
        ("find / -delete", True, True),
        ("git clean -fd", True, True),
        ("echo x > .envrc", True, True),
        ("git push --force", True, True),  # stays inside where nothing may leave
        ("echo x > docs/AGENTS.md", True, True),
        ("rm docs/CLAUDE.md", True, True),
        ("echo x > vendor/lib/.git/hooks/pre-commit", True, True),
        ("echo x > .husky/pre-commit", True, True),
    ],
)
def test_what_the_walls_hold_is_no_reason_to_ask(
    monkeypatch: pytest.MonkeyPatch, command: str, inside: bool, outside: bool
) -> None:
    """A yes to such a card let nothing out: the command failed all the same."""
    monkeypatch.setenv("HOME", "/home/person")
    work = Path("/home/person/work")
    assert asks_always(work, command, in_space=True) is inside
    assert asks_always(work, command, in_space=False) is outside


def test_a_copy_asks_before_it_deletes_the_originals_git(tmp_path: Path) -> None:
    """The space of a chat's own copy can write there: both have one store of commits."""
    main, copy = tmp_path / "main", tmp_path / "copy"
    who = ["-c", "user.name=A", "-c", "user.email=a@b.c"]
    for args in (
        ["init", "-q", "-b", "main", str(main)],
        ["-C", str(main), *who, "commit", "-q", "--allow-empty", "-m", "one"],
        ["-C", str(main), "worktree", "add", "-q", str(copy)],
    ):
        subprocess.run(["git", *args], check=True)
    for command, asks in {
        "rm -rf ../main/.git/objects": True,
        "rm -rf ../main": True,
        "echo x > ../main/.git/refs/heads/main": True,
        "rm -rf ../main/src": False,  # not open there: it fails
        "rm -rf ../main/.git/hooks": False,
        "git commit -m two": False,
    }.items():
        assert asks_always(copy, command, in_space=True) is asks, command


async def test_its_own_tmp_does_not_ask_and_what_no_wall_holds_does(
    tmp_path: Path, folder: Path
) -> None:
    model = Scripted(
        run("mkdir -p /tmp/b && cp a.txt /tmp/b/ && cat /tmp/b/a.txt && rm -rf /tmp/b"),
        run("git clean -fd"),
    )
    (folder / "a.txt").write_text("from the project\n", encoding="utf-8")
    async with closed(tmp_path / "data", folder, model) as (_, chat):
        await chat.add_user_message("Go.")
        await eventually(lambda: chat.state == "awaiting_approval", within=20)
        assert "from the project" in results(chat)[0].output
        assert [card.arguments["command"] for card in cards(chat)] == ["git clean -fd"]


@pytest.mark.parametrize("leaves", ["outside", "git push"])
async def test_what_must_leave_asks_and_runs_on_the_computer(
    tmp_path: Path, folder: Path, away: Path, leaves: str
) -> None:
    file = away / "c.txt"
    if leaves == "outside":
        step = outside(f"echo c > {file}")
    else:
        step = run(f"git push || echo c > {file}")
    async with closed(tmp_path / "data", folder, Scripted(step)) as (d, chat):
        await chat.add_user_message("Go.")
        await eventually(lambda: chat.state == "awaiting_approval", within=20)
        [card] = cards(chat)
        assert card.sandbox is not None and card.sandbox.outside
        assert card.sandbox.line == "Runs on your computer, outside the closed-off space"
        assert not file.exists()
        yes = {"type": "approve", "session_id": chat.id, "tool_call_id": card.tool_call_id}
        await d.ws.send(json.dumps(yes))
        await ended(chat)
        assert file.read_text() == "c\n"
        assert "closed-off space" not in results(chat)[0].output


async def test_at_the_end_it_waits_on_the_list(tmp_path: Path, folder: Path, away: Path) -> None:
    file = away / "c.txt"
    step = outside(f"echo c > {file}")
    model = Scripted(run("touch in.txt"), step, say("Waits."))
    async with closed(tmp_path / "data", folder, model, "at_end") as (d, chat):
        await turn(chat)
        assert codes(chat) == [None, "ask_held"] and (folder / "in.txt").exists()
        [asked] = listed(chat)
        assert asked.sandbox is not None and asked.sandbox.outside and not file.exists()
        # A yes to the call outside is none to the same command without the word.
        model.steps = iter([run(f"echo c > {file}"), step, say("Done.")])
        await answer(d, chat, allow=[asked.id])
        await ended(chat, 2)
        assert file.read_text() == "c\n"
        assert "Read-only file system" in results(chat)[2].output


async def test_a_free_chat_goes_out_without_asking(
    tmp_path: Path, folder: Path, away: Path
) -> None:
    file = away / "c.txt"
    model = Scripted(run(f"echo in > {file}"), outside(f"echo out > {file}"))
    async with closed(tmp_path / "data", folder, model, "free") as (_, chat):
        first, _ = await turn(chat)
        assert "Read-only file system" in first
        assert file.read_text() == "out\n" and cards(chat) == []


async def test_a_free_chats_commands_do_not_see_the_apps_data(tmp_path: Path, folder: Path) -> None:
    data = tmp_path / "data"
    look = f"ls -A {data}; echo x > {data}/sessions/asks.json; ls {data}/undo"
    async with closed(data, folder, Scripted(run(look)), "free") as (_, chat):
        assert (data / "sessions").is_dir()
        [out] = await turn(chat)
        print(out)
        assert out.count("Permission denied") == 3
        assert not (data / "sessions" / "asks.json").exists()


async def test_where_the_computer_requires_it_nothing_leaves(
    tmp_path: Path, folder: Path, away: Path
) -> None:
    file = away / "c.txt"
    async with closed(tmp_path / "data", folder, Scripted(outside(f"echo c > {file}"))) as (d, c):
        d.daemon.config.sandbox.default = "require"
        d.daemon._open_sessions_follow_sandbox()
        [out] = await turn(c)
        assert "let no command run outside the closed-off space" in out
        assert not file.exists()


# ── What the agent is told ──────────────────────────────────────────────


async def test_outside_is_offered_only_while_it_is_on(tmp_path: Path, folder: Path) -> None:
    seen: list[tuple[bool, bool]] = []

    class Looks(Scripted):
        async def chat_completion_stream(self, request: Any) -> AsyncIterator[Any]:
            for tool in request.tools or ():
                if tool.function.name == "shell":
                    seen.append(
                        (
                            "outside" in tool.function.parameters["properties"],
                            "closed-off space" in tool.function.description,
                        )
                    )
            async for chunk in super().chat_completion_stream(request):
                yield chunk

    async with desk(tmp_path / "data", Looks()) as d:
        chat = await d.chat(folder)
        await turn(chat)
        await switch(d, enabled=True)
        await turn(chat)
        d.daemon.config.sandbox.default = "require"
        d.daemon._open_sessions_follow_sandbox()
        await turn(chat)
    assert (seen[0], seen[-1]) == ((False, False), (False, True))
    assert (True, True) in seen


# ── Its life ────────────────────────────────────────────────────────────


def kill_space(chat: Session) -> None:
    """End the first program of the chat's space, as somebody who doesn't know it might."""
    box = chat.space._box
    assert box is not None and box.ended is None and box._first is not None
    signal.pidfd_send_signal(box._first, signal.SIGKILL)


async def test_a_server_goes_on_after_the_turn_and_quiet_leaves_nothing(
    tmp_path: Path, folder: Path
) -> None:
    model = Scripted(call("shell", command="sleep 60", background=True), say("Runs."))
    async with closed(tmp_path / "data", folder, model) as (_, chat):
        await turn(chat)
        assert chat.space.open
        await chat.shell_jobs.stop_all()
        model.steps = iter([run("true"), say("Done.")])
        await turn(chat)
        await eventually(lambda: not chat.space.open)


async def test_one_that_is_killed_is_replaced_and_the_agent_told(
    tmp_path: Path, folder: Path
) -> None:
    model = Scripted(
        run("echo kept > /tmp/kept.txt"),
        call("shell", command="sleep 60", background=True),
        say("Runs."),
    )
    async with closed(tmp_path / "data", folder, model) as (_, chat):
        await turn(chat)
        kill_space(chat)
        model.steps = iter([run("cat /tmp/kept.txt"), run("true"), say("Done.")])
        first, second = await turn(chat, "And now?")
        assert "exit code: 0" in first and "\nkept\n" in first
        assert "was opened anew, because it had ended" in first
        assert "opened anew" not in second


async def test_killed_under_a_running_command(tmp_path: Path, folder: Path) -> None:
    model = Scripted(run("touch begun; sleep 60"), run("echo again"), say("Done."))
    async with closed(tmp_path / "data", folder, model) as (_, chat):
        await chat.add_user_message("Go.")
        await eventually(lambda: (folder / "begun").exists(), within=20)
        kill_space(chat)
        await ended(chat)
        first, second = (r.output for r in results(chat))
        assert "exit code: 0" not in first
        assert "exit code: 0" in second and "opened anew" in second


async def test_a_shorter_list_ends_what_ran_with_the_longer_one(
    tmp_path: Path, folder: Path
) -> None:
    model = Scripted(call("shell", command="sleep 60", background=True), say("Runs."))
    async with closed(tmp_path / "data", folder, model) as (d, chat):
        await turn(chat)
        await switch(d, websites=["pypi.org"])
        await eventually(lambda: not chat.space.open)
        model.steps = iter([run("true"), say("Done.")])
        [out] = await turn(chat)
        assert "because its settings changed" in out


async def test_turning_it_off_ends_it_and_commands_ask_again(tmp_path: Path, folder: Path) -> None:
    model = Scripted(call("shell", command="sleep 60", background=True), say("Runs."))
    async with closed(tmp_path / "data", folder, model) as (d, chat):
        await turn(chat)
        await switch(d, enabled=False)
        await eventually(lambda: not chat.space.open)
        model.steps = iter([run("touch one.txt")])
        await chat.add_user_message("And now?")
        await eventually(lambda: chat.state == "awaiting_approval", within=20)
        await chat.stop_turn()


async def test_what_a_crash_leaves_goes_at_the_next_start(tmp_path: Path, folder: Path) -> None:
    data = tmp_path / "data"
    model = Scripted(run("mkdir -p $npm_config_cache && echo x > /tmp/x"), say("Done."))
    async with closed(data, folder, model) as (_, chat):
        await turn(chat)
        [tmp] = (data / "box").glob("*/tmp/*")
        assert (tmp / "x").exists()
        project = tmp.parent.parent
        dead = data / "box" / "a-project-without-chats" / "caches"
        dead.mkdir(parents=True)
        old = project / "tmp" / "crashed"
        old.mkdir()
    assert not tmp.exists() and old.exists()
    async with desk(data, Scripted()):
        await eventually(lambda: not dead.exists() and not old.exists())
        assert (project / "caches" / "npm").is_dir()


async def test_a_deleted_chat_takes_its_files_along(tmp_path: Path, folder: Path) -> None:
    data = tmp_path / "data"
    model = Scripted(call("shell", command="sleep 60", background=True), say("Runs."))
    async with closed(data, folder, model) as (d, chat):
        await turn(chat)
        space = chat.space
        assert space.open
        [tmp] = (data / "box").glob("*/tmp/*")
        await ask(d.ws, {"type": "delete_session", "session_id": chat.id}, "session_list")
        await eventually(lambda: not tmp.exists())
        assert not space.open


async def test_the_website_that_was_refused_is_named(tmp_path: Path, folder: Path) -> None:
    code = "import urllib.request as u; u.urlopen('http://elsewhere.test/', timeout=9)"
    model = Scripted(run(f'{sys.executable} -c "{code}"'), run("true"), say("Done."))
    async with closed(tmp_path / "data", folder, model) as (_, chat):
        first, second = await turn(chat)
        assert "did not let it reach elsewhere.test: not on the list of websites" in first
        assert "outside: true" in first and "elsewhere.test" not in second


# ── A server in it ──────────────────────────────────────────────────────

SERVE = (
    "import http.server as h, sys\n"
    "class H(h.BaseHTTPRequestHandler):\n"
    "    def do_GET(self):\n"
    "        self.send_response(200); self.end_headers()\n"
    "        self.wfile.write(b'from the space')\n"
    "    def log_message(self, *a): pass\n"
    "h.HTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()\n"
)


def free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return int(one.getsockname()[1])


async def served(folder: Path, chat: Session, model: Scripted, *ports: int) -> None:
    """The agent starts a server on each of *ports*, in the background."""
    (folder / "serve.py").write_text(SERVE, encoding="utf-8")
    start = " & ".join(f"{sys.executable} serve.py {port}" for port in ports)
    model.steps = iter([call("shell", command=f"{start}; wait", background=True), say("Runs.")])
    await turn(chat)
    box = chat.space._box
    assert box is not None
    await eventually(lambda: set(ports) <= box.ports(), within=20)


async def body(port: int) -> str:
    def get() -> str:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as page:
            return str(page.read().decode())

    return await asyncio.to_thread(get)


async def test_the_window_and_the_browser_reach_a_server(tmp_path: Path, folder: Path) -> None:
    model = Scripted()
    async with closed(tmp_path / "data", folder, model) as (d, chat):
        first, second, nobody = free_port(), free_port(), free_port()
        await served(folder, chat, model, first, second)
        with pytest.raises(OSError, match="refused"):
            await body(first)
        ask_for = {"type": "reach_server", "session_id": chat.id}
        told = await ask(d.ws, {**ask_for, "port": nobody}, "server_reached")
        assert told["at"] is None
        told = await ask(d.ws, {**ask_for, "port": first}, "server_reached")
        assert (told["port"], told["at"]) == (first, first)
        # The page talks to the other one too.
        assert (await body(first), await body(second)) == ("from the space",) * 2
        # Gone with the server.
        await chat.shell_jobs.stop_all()
        model.steps = iter([run("sleep 60 > /dev/null 2>&1 &"), say("Done.")])
        await turn(chat)
        await eventually(lambda: chat.space._box is None or chat.space._box.ways == set())


async def test_a_port_that_is_taken_here_leads_there_by_another(
    tmp_path: Path, folder: Path
) -> None:
    model = Scripted()
    async with closed(tmp_path / "data", folder, model) as (_, chat):
        with socket.create_server(("127.0.0.1", 0)) as theirs:
            port = int(theirs.getsockname()[1])
            await served(folder, chat, model, port)
            url = f"http://localhost:{port}/a"
            out = await browser_navigate(chat, MockBrowserDriver(), url=url)
            assert f"Port {port} is taken on this computer" in out
            at = await chat.way_to(port)
            assert at not in (None, port) and f"http://localhost:{at}/a" in out
            assert await body(at) == "from the space"


@pytest.mark.real_browser
@pytest.mark.skipif(not find_browser(), reason="no Chrome, Edge, Chromium or Brave here")
@pytest.mark.parametrize("taken", [False, True])
async def test_the_page_check_opens_a_server_in_it(
    tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch, taken: bool
) -> None:
    monkeypatch.setattr(chrome, "ways_to_draw", lambda: ("software",))
    monkeypatch.setattr(chrome, "find_browser", find_browser)  # the tests have none otherwise
    browser = ChromeBrowser(tmp_path / "browser")
    model = Scripted()
    async with closed(tmp_path / "data", folder, model) as (_, chat):
        theirs = socket.create_server(("127.0.0.1", 0))
        port = int(theirs.getsockname()[1])
        if not taken:
            theirs.close()
        try:
            await served(folder, chat, model, port)
            steps = [{"expect": "document.body.innerText.trim() === 'from the space'"}]
            seen = await browser_check(chat, browser, open=f"localhost:{port}/", steps=steps)
            assert seen.check_code == 0, seen.text
            assert (f"Port {port} is taken on this computer" in seen.text) is taken
        finally:
            theirs.close()
            await browser.aclose()


@pytest.mark.parametrize(
    ("url", "port"),
    [
        ("http://localhost:5173/a", 5173),
        ("http://127.0.0.1", 80),
        ("https://[::1]:8443/", 8443),
        ("http://app.localhost:3000", 3000),
        ("http://0.0.0.0:8000/", 8000),
        ("http://192.168.0.7:8000/", None),
        ("http://localhost.example.com:80", None),
        ("http://example.com:5173", None),
        ("file:///etc/passwd", None),
        ("http://localhost:99999", None),
        ("nonsense", None),
    ],
)
def test_which_addresses_are_this_computers(url: str, port: int | None) -> None:
    assert own_port(url) == port


def test_only_the_port_changes() -> None:
    assert with_port("http://me:pw@[::1]:80/a?b=c#d", 9) == "http://me:pw@[::1]:9/a?b=c#d"
    assert with_port("http://localhost/x", 9) == "http://localhost:9/x"


def test_the_words_of_the_protocol() -> None:
    from tstd.protocol import parse_client_message

    said = parse_client_message(json.dumps({"type": "set_closed_space", "enabled": True}))
    assert (said.enabled, said.websites) == (True, None)  # type: ignore[union-attr]
    assert asyncio  # the engine's tests above run on it
