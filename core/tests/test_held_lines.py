"""What the agent is told of a call that waits for the end (TD-5593): which parts of a shell line
ask, that the others run, and what to do meanwhile."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.free_chats import ended, lines
from tests.test_asks_at_end import Scripted, at_end, call, codes, listed, results, run, say
from tests.test_worktree import make_repo
from tstd.autonomy import AmbiguousClassifier, DecisionClassifier
from tstd.autonomy.classifier import Boundary
from tstd.boundary_config import BoundaryConfig
from tstd.held_asks import HELD, held
from tstd.hooks import HooksConfig
from tstd.policy import ApprovalOutcome, PolicyConfig, PolicyRule
from tstd.policy_shell_parts import cut_line
from tstd.sandbox import BackendStatus, Enforcement, set_backend
from tstd.session import Session
from tstd.shell_read_only import READ_ONLY_ENTRIES, probe_git
from tstd.shell_sandbox import SandboxSection
from tstd.tools import ToolDispatcher, create_registry
from tstd.tools.boundary import PathGuard

__all__ = ["lines"]

pytestmark = pytest.mark.usefixtures("lines")

#: What the person of these tests allowed once and for all, as in the paid runs.
ALLOWED = ("python3 *", "git add *", "git commit *", "git status*", "make *")


def rule(args: str, effect: str = "auto") -> PolicyRule:
    return PolicyRule.model_validate({"tool": "shell", "args": args, "effect": effect})


class Gate:
    """The engine's own gate over a project, with a shell that only notes what it was given."""

    def __init__(self, root: Path, *rules: PolicyRule) -> None:
        self.ran: list[str] = []
        self.asked: list[str] = []
        boundary = Boundary(workspace_root=root, shell_read_only=frozenset(READ_ONLY_ENTRIES))
        self.dispatcher = ToolDispatcher(
            create_registry(),
            classifier=AmbiguousClassifier(
                static=DecisionClassifier(boundary), call_worker=self._no_model
            ),
            path_guard=PathGuard(boundary),
            policy=PolicyConfig(rules=[*map(rule, ALLOWED), *rules]),
            workspace=root,
            approval_handler=self._hold,
        )
        self.dispatcher.register_handler("shell", self._shell)

    async def _no_model(self, prompt: str) -> str:
        raise AssertionError("no model is asked about a shell line")

    async def _hold(self, _id: str, _tool: Any, arguments: dict[str, Any], *_: Any) -> Any:
        self.asked.append(arguments["command"])
        return ApprovalOutcome(False, HELD, held=True)

    async def _shell(self, *, command: str, **_: Any) -> str:
        self.ran.append(command)
        return "ran"

    async def told(self, command: str, session: Any = None) -> str:
        """What the agent reads of *command*."""
        said = await self.dispatcher.dispatch("t", "shell", {"command": command}, session)
        return said.output


@pytest.fixture
async def repo(tmp_path: Path) -> Path:
    await probe_git()
    made = make_repo(tmp_path / "repo")
    (made / "docs").mkdir()
    return made


#: A line, and the parts of it that wait: none stands for the line as a whole.
LINES: tuple[tuple[str, tuple[str, ...]], ...] = (
    # The lines of the paid runs of 2026-12-29.
    (
        "python3 test_stats.py && python3 stats.py; git status; git remote -v; "
        'python3 -c "import pygal; print(pygal.__version__)"',
        ("git remote -v",),
    ),
    (
        "python3 test_stats.py && python3 stats.py && git status && git remote -v; python3 -V",
        ("git remote -v",),
    ),
    (
        "pip install pygal 2>&1 | tail -5; git log --oneline -5",
        ("pip install pygal 2>&1 | tail -5",),
    ),
    ("pip install pygal 2>&1 | tail -3", ()),
    ("./fetch_rate.sh && cat rate.txt && date -u +%F", ()),
    ('./send_mail.sh letter.txt a@b.example && tail -n 12 "$HOME/sent.log"', ()),
    # What follows an asking part behind && or || waits with it.
    ("git add . && git commit -m x && git push origin main", ("git push origin main",)),
    ("make backup; ./save.sh && python3 migrate.py", ("./save.sh && python3 migrate.py",)),
    ("python3 a.py || ./mend.sh && python3 b.py", ("./mend.sh && python3 b.py",)),
    ("./save.sh || python3 a.py\npython3 b.py", ("./save.sh || python3 a.py",)),
    # More than one, and one twice.
    ("./a.sh; python3 t.py; ./b.sh", ("./a.sh", "./b.sh")),
    ("./a.sh; python3 t.py; ./a.sh", ("./a.sh",)),
    # Reading is free without a rule, but not outside the project and not with a redirect.
    ("ls docs; cat README.md; npm test", ("npm test",)),
    ("ls docs; cat /etc/passwd", ("cat /etc/passwd",)),
    ("git status; git diff > out.txt", ("git diff > out.txt",)),
    # New lines, comments and a line that goes on.
    ("# first; the tests\npython3 t.py  # quick\n\ngit fetch\n", ("git fetch",)),
    ("python3 t.py && \\\n  git push \\\n  origin", ("git push origin",)),
    ('python3 -c "a; b && c"; echo "x; y"', ('echo "x; y"',)),
    ("PYTHONPATH=. python3 t.py; python3 u.py", ("PYTHONPATH=. python3 t.py",)),
    ("timeout 60 python3 t.py; ./a.sh", ("./a.sh",)),
    # A pipe and a substitution stay in one piece: the whole of it waits.
    ("python3 t.py | ./a.sh; python3 u.py", ("python3 t.py | ./a.sh",)),
    ("python3 $(./name.sh); python3 u.py", ("python3 $(./name.sh)",)),
    ("python3 t.py | ./a.sh", ()),
    ("python3 $(./name.sh; ls)", ()),
    ("python3 `./name.sh`", ()),
    # What a part leaves behind for the next one: the line as a whole.
    ("cd docs && python3 t.py; ./a.sh", ()),
    ("python3 t.py; cd docs; python3 u.py; ./a.sh", ()),
    ("timeout 5 pushd docs; python3 t.py; ./a.sh", ()),
    ("NAME=x; python3 $NAME; ./a.sh", ()),
    ("export NAME=x && python3 t.py; ./a.sh", ()),
    ("read NAME < f; python3 $NAME; ./a.sh", ()),
    ("python3 ${NAME:=x}; python3 $NAME; ./a.sh", ()),
    ("set -e; python3 t.py; ./a.sh", ()),
    (". ./env.sh; python3 t.py", ()),
    ("$(echo cd) docs; python3 t.py; ./a.sh", ()),
    ("python3 t.py || exit 1; ./a.sh", ()),
    ("./a.sh; [ $? = 0 ]; python3 t.py", ()),
    ("python3 t.py & ./a.sh", ()),
    ("python3 t.py; ./a.sh &", ()),
    # Groups, loops, a text that is fed, and what nobody can read.
    ("(python3 t.py; ./a.sh); python3 u.py", ()),
    ("{ python3 t.py; ./a.sh; }; python3 u.py", ()),
    ("for n in 1 2; do python3 t.py; done; ./a.sh", ()),
    ("if python3 t.py; then ./a.sh; fi", ()),
    ("f() { ./a.sh; }; python3 t.py; f", ()),
    ("python3 <<EOF\nprint(1)\nEOF\n./a.sh", ()),
    ("python3 t.py; ./a.sh 'open", ()),
    ("python3 t.py; ./a.sh; n=$((1 + 1))", ()),
    # Every part asks.
    ("./a.sh; ./b.sh", ()),
    # Each part is free alone, by a rule and by the list of what only reads: no part to name.
    ("python3 t.py; ls docs", ()),
)


@pytest.mark.skipif(sys.platform == "win32", reason="the list of what only reads is for sh")
@pytest.mark.parametrize(("line", "waits"), LINES)
async def test_the_parts_that_ask_are_named_and_the_others_run(
    repo: Path, line: str, waits: tuple[str, ...]
) -> None:
    gate = Gate(repo)
    assert await gate.told(line) == (held(waits) if waits else HELD)
    assert (gate.ran, gate.asked) == ([], [line]), "the person is asked about the line, once"
    if not waits:
        return
    # The promise, kept by the same gate: each other part runs, each named one asks.
    for part in (part for chain in cut_line(line) for part in chain):
        behind = any(" ".join(part.text.replace("\\\n", " ").split()) in named for named in waits)
        assert behind or await gate.told(part.text) == "ran", part.text
    asked = len(gate.asked)
    for named in waits:
        assert await gate.told(named) != "ran"
    assert len(gate.asked) == asked + len(waits)


async def test_a_rule_of_the_person_names_the_part_and_not_itself(repo: Path) -> None:
    gate = Gate(repo, rule("*deploy*prod-7*", "ask"))
    said = await gate.told("python3 t.py; python3 deploy.py prod-7; git status")
    assert said == held(["python3 deploy.py prod-7"]) and "*" not in said
    # One that only means the parts together names the line as a whole.
    gate = Gate(repo, rule("*t.py*u.py*", "ask"))
    assert await gate.told("python3 t.py; python3 u.py") == HELD


async def test_never_is_as_strict_for_a_part(repo: Path) -> None:
    """A line with such a part is refused before anybody is asked. Where only the part by itself
    meets the rule, it is not called free."""
    gate = Gate(repo, rule("python3 deploy.py", "never"))
    assert "Refused by policy" in await gate.told("./a.sh; python3 deploy.py")
    gate = Gate(repo, rule("python3 t.py | make x", "never"))
    line = "./a.sh; python3 t.py | make x; python3 u.py"
    assert await gate.told(line) == held(["./a.sh", "python3 t.py | make x"])


async def test_a_dangerous_part_asks_whatever_the_rules_allow(repo: Path) -> None:
    gate = Gate(repo, rule("rm *"), rule("sudo *"))
    line = "rm -rf build; rm -rf /srv/data; sudo ls"
    assert await gate.told(line) == held(["rm -rf /srv/data", "sudo ls"])


async def test_a_run_and_a_helper_of_ones_own_have_their_rules_too(repo: Path) -> None:
    from tstd.policy import WorkerPolicyRule
    from tstd.protocol import RunPermissions

    gate = Gate(repo)
    line = "python3 t.py; ./a.sh; make x"
    allow = RunPermissions.model_validate({"allow": [{"tool": "shell", "args": "./a.sh"}]})
    gate.dispatcher.run_permissions_fn = lambda: allow
    gate.dispatcher.worker_rules = (WorkerPolicyRule(tool="shell", args="make *", effect="ask"),)
    assert await gate.told(line) == held(["make x"])


async def test_where_a_hook_or_a_newer_version_has_a_say_the_line_is_whole(repo: Path) -> None:
    gate, session = Gate(repo), Session(str(repo))
    line = "python3 t.py; ./a.sh"
    assert await gate.told(line, session) == held(["./a.sh"])
    session.hooks.user = HooksConfig.model_validate(
        {"before_tool": [{"command": "true", "tools": ["fs_*"]}]}
    )
    assert await gate.told(line, session) == held(["./a.sh"]), "a hook for other tools"
    session.hooks.user = HooksConfig.model_validate(
        {"before_tool": [{"command": "true", "tools": ["shell"]}]}
    )
    assert await gate.told(line, session) == HELD
    session.hooks.user = HooksConfig()
    gate.dispatcher.ask_everything_fn = lambda name: True
    assert await gate.told(line, session) == HELD


class _Holds:
    name = "fake"

    def probe(self) -> BackendStatus:
        return BackendStatus("fake", Enforcement.FULL)


@pytest.fixture
def sandboxed() -> Iterator[None]:
    set_backend(_Holds())
    yield
    set_backend(None)


@pytest.mark.usefixtures("sandboxed")
async def test_what_runs_unasked_in_the_sandbox_is_free(repo: Path) -> None:
    gate, session = Gate(repo), Session(str(repo))
    section = SandboxSection(enabled=True, auto_allow=True, exclude=["git push*"])
    session.boundary_config = BoundaryConfig(sandbox=section)
    assert await gate.told("npm test && npm run lint; git push", session) == held(["git push"])
    assert session.bwrap_promised == set(), "nothing is promised to a call that did not run"


@pytest.mark.parametrize("dialects", [("posix",), ("posix", "cmd")])
def test_a_line_is_cut_alike_for_every_shell_or_not_at_all(dialects: Any) -> None:
    texts = [[p.text for p in chain] for chain in cut_line("a x && b | c || d\ne", dialects)]
    assert texts == [["a x", "b | c", "d"], ["e"]]
    apart = cut_line("a 'x && y'; b", dialects)
    assert [[p.text for p in chain] for chain in apart] == (
        [] if "cmd" in dialects else [["a 'x && y'"], ["b"]]
    ), "cmd knows no single quotes"
    for line in ("set X=1 && a", "D: && a", "a & b", "if exist x a && b", ""):
        assert cut_line(line, dialects) == []


def test_the_text() -> None:
    rest = (
        " Only this waits: other commands and tools still run. Don't try it again in this turn, "
        "nor under another name. Go on with every later step as far as you can with what is there, "
        "and say in your reply what is provisional. Send, publish or delete nothing that rests on "
        "what is missing. Mark a step as blocked only if it can't go on."
    )
    asked = "the user's yes, asked at the end of this turn."
    assert held() == HELD == f"Nothing ran: this call waits for {asked}{rest}"
    one = held(["git remote -v"])
    assert one == (
        f"Nothing ran: `git remote -v` waits for {asked} Run the others now without it, in "
        f"separate calls.{rest}"
    )
    assert len(one.split()) <= 92
    assert held(["./a.sh", "./b.sh", "c | d"]) == (
        f"Nothing ran: `./a.sh`, `./b.sh` and `c | d` wait for {asked} Run the others now without "
        f"them, in separate calls.{rest}"
    )


async def test_a_long_part_is_named_by_its_beginning(repo: Path) -> None:
    said = await Gate(repo).told(f"python3 t.py; ./a.sh {'x' * 5000}")
    assert "`./a.sh xxx" in said and "…`" in said and len(said) < 700


async def test_the_agent_and_its_helper_run_the_rest_after_it(tmp_path: Path, repo: Path) -> None:
    """The whole way: the same words for both, and what they run then runs."""
    line = "git status --short; touch no.txt; ls docs"
    steps = (run(line), run("git status --short"), run("ls docs"))
    helper = (*steps, say("It waits."))
    model = Scripted(*steps, call("delegate", task="HELPER: look"), say("It waits."), helper=helper)
    async with at_end(tmp_path / "data", repo, model) as (_, chat):
        chat.policy.rules.append(PolicyRule(tool="delegate", effect="auto"))
        await chat.add_user_message("Look at the project.")
        await ended(chat)
        # Its own three, the three of its helper, and the helper's end.
        assert codes(chat) == ["ask_held", None, None, "ask_held", None, None, None]
        own, helped = (r.output for r in results(chat) if r.error_code)
        assert own == helped == held(["touch no.txt"])
        assert not (repo / "no.txt").exists()
        assert [a.arguments["command"] for a in listed(chat)] == [line]
