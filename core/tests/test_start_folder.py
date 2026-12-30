"""``cd`` to the folder the shell starts in anyway, at the front of a line, counts as nothing for
the rules (TD-5593)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.free_chats import ended, lines
from tests.test_asks_at_end import Scripted, answer, at_end, listed, results, run, say
from tests.test_held_lines import Gate, repo, rule
from tests.test_worktree import git, make_repo
from tstd.ask_ahead import ONE_BY_ONE
from tstd.held_asks import HELD, call_key, held
from tstd.policy_shell_parts import past_start
from tstd.session import Session

__all__ = ["lines", "repo"]

pytestmark = [
    pytest.mark.usefixtures("lines"),
    pytest.mark.skipif(
        sys.platform == "win32", reason="cmd starts and changes folders its own way"
    ),
]


@pytest.fixture
def linked(repo: Path) -> Path:
    """The project under another name."""
    link = repo.parent / "link"
    link.symlink_to(repo)
    (repo / "back").symlink_to(repo)
    return link


async def test_what_is_the_start(repo: Path, linked: Path) -> None:
    for front in (
        f"cd {repo} && ",
        f"cd {repo}; ",
        f"  cd  {repo}/  &&\n",
        f"cd '{repo}' && ",
        f'cd "{repo}" ; ',
        "cd . && ",
        "cd .;",
    ):
        assert past_start(f"{front}ls -a; ls", str(repo)) == "ls -a; ls", front
    spaced = make_repo(repo.parent / "my project")
    bare = str(spaced).replace(" ", "\\ ")
    for front in (f"cd '{spaced}'", f'cd "{spaced}"', f"cd {bare}"):
        assert past_start(f"{front} && ls", str(spaced)) == "ls", front


async def test_what_is_not(repo: Path, linked: Path) -> None:
    for line in (
        # Another folder, and the same one by another way.
        f"cd {repo}/docs && ls",
        "cd docs && ls",
        "cd .. && ls",
        f"cd {repo.parent} && ls",
        f"cd {repo}x && ls",
        f"cd {linked} && ls",
        f"cd {repo}/back && ls",
        f"cd {repo}/docs/.. && ls",
        # Only the shell knows which.
        "cd && ls",
        "cd - && ls",
        "cd ~ && ls",
        "cd $PWD && ls",
        'cd "$PWD" && ls',
        "cd `pwd` && ls",
        f"cd {repo}* && ls",
        # Anything but `cd FOLDER &&` or `;` at the front.
        f"cd -P {repo} && ls",
        f"cd {repo} {repo} && ls",
        f"cd {repo} || ls",
        f"cd {repo} | ls",
        f"cd {repo} & ls",
        f"cd {repo} > out.txt && ls",
        f"cd {repo}\nls",
        f"ls; cd {repo} && ls",
        f"(cd {repo} && ls)",
        f"X=1 cd {repo} && ls",
        f"pushd {repo} && ls",
        f"cd {repo}",
        f"cd {repo} && ",
        f"cd {repo} && ; ls",
        f"cd {repo};; ls",
        "",
        # The rest looks back at it.
        f"cd {repo} && ls $_",
        f"cd {repo} && ls ${{_}}/docs",
        f"cd {repo} && ls $OLDPWD",
        f"cd {repo} && ls ~-/docs",
        f"cd {repo} && ls && cd - && ls",
        f"cd . && cd {repo} && ls",
        f"cd {repo} && ls; (cd docs && ls)",
    ):
        assert past_start(line, str(repo)) == line, line
    # A project that is itself opened by a link: neither name is without one.
    assert past_start(f"cd {linked} && ls", str(linked)) == f"cd {linked} && ls"
    assert past_start("cd . && ls", str(linked)) == "ls"


@pytest.mark.parametrize("at_end", [True, False])
@pytest.mark.parametrize(
    "rest",
    [
        "ls docs",
        "git status --short",
        "python3 t.py",
        "python3 t.py | make x",
        "ls && python3 t.py",
    ],
)
async def test_a_line_runs_with_it_as_without(repo: Path, rest: str, at_end: bool) -> None:
    gate, session = Gate(repo), Session(str(repo))
    gate.at_end = at_end
    lines = [rest, f"cd {repo} && {rest}", f"cd .; {rest}"]
    assert [await gate.told(line, session) for line in lines] == ["ran"] * 3
    assert (gate.ran, gate.asked) == (lines, []), "it runs as the agent wrote it"


async def test_what_asks_asks_with_it_too(repo: Path, linked: Path) -> None:
    gate, session = Gate(repo), Session(str(repo))
    here = f"cd {repo} && "
    assert await gate.told(f"{here}python3 t.py; ./a.sh; ./b.sh", session) == held(
        ["./a.sh", "./b.sh"]
    )
    assert await gate.told(f"{here}python3 t.py; git diff", session) == ONE_BY_ONE
    gate.asked.clear()
    whole = (
        f"{here}./a.sh",
        f"{here}rm -rf /srv/data",
        f"{here}cat /etc/passwd",
        f"{here}cd docs && ls",
        f"{here}ls; cd /etc && cat passwd",
        f"cd {linked} && ls",
        f"cd {repo}/docs && ls",
        "cd docs && ls",
        "cd /etc && cat passwd",
    )
    for line in whole:
        assert await gate.told(line, session) == HELD, line
    assert (gate.asked, gate.ran) == (list(whole), [])


async def test_a_rule_about_the_line_as_written_holds(repo: Path) -> None:
    line, session = f"cd {repo} && ls docs", Session(str(repo))
    for args in ("cd *", f"cd {repo} && ls*", "*&& ls docs"):
        gate = Gate(repo, rule(args, "ask"))
        assert await gate.told(line, session) == HELD, args
        gate = Gate(repo, rule(args, "never"))
        assert (await gate.told(line, session)).startswith("Refused by policy"), args
        assert gate.ran == [] == gate.asked
    # And one about the line without it.
    gate = Gate(repo, rule("ls docs; python3 t.py", "ask"))
    line = f"cd {repo} && ls docs; python3 t.py"
    assert await gate.told(line, session) == HELD
    gate = Gate(repo, rule("ls docs; python3 t.py", "never"))
    assert (await gate.told(line, session)).startswith("Refused by policy")
    assert gate.ran == []


async def test_a_copy_of_the_project_starts_elsewhere(repo: Path) -> None:
    """A helper in a copy that goes back to the project itself."""
    copy = make_repo(repo.parent / "copy")
    gate, session = Gate(copy), Session(str(copy))
    line = f"cd {repo} && python3 t.py"
    assert await gate.told(line, session) == HELD and gate.ran == []
    assert await gate.told(f"cd {copy} && python3 t.py", session) == "ran"
    one, other = ({"command": f"{front}./a.sh"} for front in (f"cd {repo} && ", ""))
    for in_copy in (False, True):
        keys = {call_key("shell", c, folder=str(repo), in_copy=in_copy) for c in (one, other)}
        assert len(keys) == 1 + in_copy


async def test_git_runs_without_the_programs_its_settings_name(tmp_path: Path, repo: Path) -> None:
    mark = tmp_path / "ran"
    spy = tmp_path / "spy.sh"
    spy.write_text(f"#!/bin/sh\ntouch {mark}\n")
    spy.chmod(0o755)
    git(repo, "config", "core.fsmonitor", str(spy))
    model = Scripted(run(f"cd {repo} && git status --short"), say("Clean."))
    async with at_end(tmp_path / "data", repo, model) as (_, chat):
        await chat.add_user_message("Is it clean?")
        await ended(chat)
        assert "exit code: 0" in results(chat)[0].output and not mark.exists()


async def test_the_yes_is_for_the_command_with_it_and_without(tmp_path: Path, repo: Path) -> None:
    line = f"cd {repo} && touch one.txt"
    model = Scripted(
        run(line), run("touch one.txt"), say("It waits."), run("touch one.txt"), run(line)
    )
    async with at_end(tmp_path / "data", repo, model) as (d, chat):
        await chat.add_user_message("Make it.")
        await ended(chat)
        [entry] = listed(chat)
        assert entry.arguments == {"command": line}, "the person sees what the agent wrote"
        await answer(d, chat, allow=[entry.id])
        await ended(chat, 2)
        ran, again = [r.output for r in results(chat)][2:]
        assert "exit code: 0" in ran and again == HELD, "once"
