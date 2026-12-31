"""A shell line part by part (TD-5593): only the parts that ask wait for the end, the agent is
told which, and a line none of whose parts asks runs."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.free_chats import ended, lines
from tests.test_asks_at_end import (
    Scripted,
    answer,
    at_end,
    call,
    codes,
    endings,
    listed,
    results,
    run,
    say,
)
from tests.test_worktree import make_repo
from tstd.alerts import alert_for
from tstd.ask_ahead import ONE_BY_ONE, allowed_alone, refused_part
from tstd.autonomy import AmbiguousClassifier, DecisionClassifier
from tstd.autonomy.classifier import Boundary
from tstd.boundary_config import BoundaryConfig
from tstd.held_asks import HELD, REFUSED, HeldAsks, held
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
        self.at_end = True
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
        self.dispatcher.asks_at_end_fn = lambda: self.at_end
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


#: The line waits as a whole.
WHOLE = None
#: A line, and the parts of it that wait, each as the person is asked about it.
LINES: tuple[tuple[str, tuple[str, ...] | None], ...] = (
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
    ("pip install pygal 2>&1 | tail -3", WHOLE),
    ("./fetch_rate.sh && cat rate.txt && date -u +%F", WHOLE),
    ('./send_mail.sh letter.txt a@b.example && tail -n 12 "$HOME/sent.log"', WHOLE),
    # What follows an asking part behind && or || waits with it.
    ("git add . && git commit -m x && git push origin main", ("git push origin main",)),
    ("make backup; ./save.sh && python3 migrate.py", ("./save.sh && python3 migrate.py",)),
    ("python3 a.py || ./mend.sh && python3 b.py", ("./mend.sh && python3 b.py",)),
    ("./save.sh || python3 a.py\npython3 b.py", ("./save.sh || python3 a.py",)),
    # More than one, and one twice.
    ("./a.sh; python3 t.py; ./b.sh", ("./a.sh", "./b.sh")),
    ("./a.sh; python3 t.py; ./a.sh", ("./a.sh",)),
    ("./a.sh; ./b.sh", ("./a.sh", "./b.sh")),
    # Reading is free without a rule, but not outside the project and not with a redirect.
    ("ls docs; cat README.md; npm test", ("npm test",)),
    ("ls docs; cat /etc/passwd", ("cat /etc/passwd",)),
    ("git status; git diff > out.txt", ("git diff > out.txt",)),
    # New lines, comments and a line that goes on.
    ("# first; the tests\npython3 t.py  # quick\n\ngit fetch\n", ("git fetch",)),
    ("python3 t.py && \\\n  git push \\\n  origin", ("git push \\\n  origin",)),
    ('python3 -c "a; b && c"; echo "x; y"', ('echo "x; y"',)),
    ("PYTHONPATH=. python3 t.py; python3 u.py", ("PYTHONPATH=. python3 t.py",)),
    ("timeout 60 python3 t.py; ./a.sh", ("./a.sh",)),
    # A pipe and a substitution stay in one piece: the whole of it waits.
    ("python3 t.py | ./a.sh; python3 u.py", ("python3 t.py | ./a.sh",)),
    ("python3 $(./name.sh); python3 u.py", ("python3 $(./name.sh)",)),
    ("python3 t.py | ./a.sh", WHOLE),
    ("python3 $(./name.sh; ls)", WHOLE),
    ("python3 `./name.sh`", WHOLE),
    # What a part leaves behind for the next one: the line as a whole.
    ("cd docs && python3 t.py; ./a.sh", WHOLE),
    ("python3 t.py; cd docs; python3 u.py; ./a.sh", WHOLE),
    ("timeout 5 pushd docs; python3 t.py; ./a.sh", WHOLE),
    ("NAME=x; python3 $NAME; ./a.sh", WHOLE),
    ("export NAME=x && python3 t.py; ./a.sh", WHOLE),
    ("read NAME < f; python3 $NAME; ./a.sh", WHOLE),
    ("python3 ${NAME:=x}; python3 $NAME; ./a.sh", WHOLE),
    ("set -e; python3 t.py; ./a.sh", WHOLE),
    (". ./env.sh; python3 t.py", WHOLE),
    ("$(echo cd) docs; python3 t.py; ./a.sh", WHOLE),
    ("python3 t.py || exit 1; ./a.sh", WHOLE),
    ("./a.sh; [ $? = 0 ]; python3 t.py", WHOLE),
    ("python3 t.py & ./a.sh", WHOLE),
    ("python3 t.py; ./a.sh &", WHOLE),
    # Groups, loops, a text that is fed, and what nobody can read.
    ("(python3 t.py; ./a.sh); python3 u.py", WHOLE),
    ("{ python3 t.py; ./a.sh; }; python3 u.py", WHOLE),
    ("for n in 1 2; do python3 t.py; done; ./a.sh", WHOLE),
    ("if python3 t.py; then ./a.sh; fi", WHOLE),
    ("f() { ./a.sh; }; python3 t.py; f", WHOLE),
    ("python3 <<EOF\nprint(1)\nEOF\n./a.sh", WHOLE),
    ("python3 t.py; ./a.sh 'open", WHOLE),
    ("python3 t.py; ./a.sh; n=$((1 + 1))", WHOLE),
)


@pytest.mark.skipif(sys.platform == "win32", reason="the list of what only reads is for sh")
@pytest.mark.parametrize(("line", "waits"), LINES)
async def test_the_parts_that_ask_wait_and_the_others_run(
    repo: Path, line: str, waits: tuple[str, ...] | None
) -> None:
    gate = Gate(repo)
    said = await gate.told(line)
    assert gate.ran == [], "nothing of a line runs before its answer"
    if waits is WHOLE:
        assert (said, gate.asked) == (HELD, [line])
        return
    others = [p.text for ch in cut_line(line) for p in ch if not any(p.text in w for w in waits)]
    assert (said, gate.asked) == (held(waits, bool(others)), list(waits))
    # The promise, kept by the same gate: each other part runs, each named one asks.
    for part in others:
        assert await gate.told(part) == "ran", part
    for part in waits:
        assert await gate.told(part) == HELD, "the same call as the one that was asked about"
    assert gate.asked == [*waits, *waits]


#: Lines of which no part asks, and how they run: at once, or only in calls of their own.
FREE = (
    ("python3 t.py; ls docs", True),
    ("ls docs; python3 t.py", True),
    ("python3 t.py && cat README.md || make x\nwc -l README.md", True),
    ("git add . && git commit -m x", True),
    ("ls docs && git add . && git commit -m x", True),
    # A rule lets it run, and it only reads: nothing has moved for the next one.
    ("git status && cat README.md", True),
    ("echo ---; cat README.md; sed -n 1,5p README.md; ls docs", True),
    # What the list lets read could be something else by then.
    ("ln -s /etc x; cat x/passwd", False),
    ("git config core.pager ./a.sh; cat README.md", False),
    ("python3 t.py; ln -sfn /etc docs && ls docs", False),
    ("make x | ln -s /etc x; cat x/passwd", False),
    # By itself git reads with its own programs off.
    ("python3 t.py; git diff", False),
    ("git diff && python3 t.py", False),
)


@pytest.mark.skipif(sys.platform == "win32", reason="the list of what only reads is for sh")
@pytest.mark.parametrize("at_end", [True, False])
@pytest.mark.parametrize(("line", "runs"), FREE)
async def test_a_line_of_free_parts_runs_where_two_calls_would_do_the_same(
    repo: Path, line: str, runs: bool, at_end: bool
) -> None:
    gate = Gate(repo, rule("ln *"), *map(rule, ("git config *", "git status*", "echo *", "sed *")))
    gate.at_end = at_end
    said = await gate.told(line)
    if runs:
        assert (said, gate.ran, gate.asked) == ("ran", [line], [])
    elif at_end:
        assert (said, gate.ran, gate.asked) == (ONE_BY_ONE, [], [])
    else:
        assert (gate.ran, gate.asked) == ([], [line])
    asked = len(gate.asked)
    for part in (part.text for chain in cut_line(line) for part in chain):
        assert await gate.told(part) == "ran", part
    assert len(gate.asked) == asked


async def test_the_entries_that_let_a_part_run_are_in_the_audit(repo: Path) -> None:
    said = await Gate(repo).dispatcher.dispatch(
        "t", "shell", {"command": "ls docs; python3 t.py; cat README.md"}, None
    )
    assert (said.status, said.allowed_by) == ("success", ("ls", "cat"))


@pytest.mark.parametrize("effect", ["ask", "never"])
async def test_a_rule_that_means_the_whole_line_holds(repo: Path, effect: str) -> None:
    gate = Gate(repo, rule("*t.py*ls*", effect))
    said = await gate.told("python3 t.py; ls docs")
    assert gate.ran == []
    assert said == HELD if effect == "ask" else said.startswith("Refused by policy")


async def test_a_chat_that_asks_at_once_asks_about_the_line_as_it_is(repo: Path) -> None:
    gate = Gate(repo)
    gate.at_end = False
    line = "python3 t.py; ./a.sh"
    assert await gate.told(line) == HELD and gate.asked == [line]


async def test_a_rule_of_the_person_names_the_part_and_not_itself(repo: Path) -> None:
    gate = Gate(repo, rule("*deploy*prod-7*", "ask"))
    said = await gate.told("python3 t.py; python3 deploy.py prod-7; git status")
    assert said == held(["python3 deploy.py prod-7"]) and "*" not in said


async def test_never_is_as_strict_for_a_part(repo: Path) -> None:
    """A line with such a part is refused before anybody is asked, also where only the part by
    itself meets the rule."""
    for never, line in (
        ("python3 deploy.py", "./a.sh; python3 deploy.py"),
        ("python3 t.py | make x", "./a.sh; python3 t.py | make x; python3 u.py"),
    ):
        gate = Gate(repo, rule(never, "never"))
        assert (await gate.told(line)).startswith("Refused by policy")
        assert (gate.ran, gate.asked) == ([], [])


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
    # In one line the test would run outside, where it asks.
    gate.dispatcher.policy = PolicyConfig(rules=[rule("git push*")])
    assert await gate.told("npm test; git push", session) == ONE_BY_ONE
    assert session.bwrap_promised == set(), "nothing is promised to a call that did not run"


@pytest.mark.usefixtures("sandboxed")
async def test_a_closed_space_part_does_not_run_outside_beside_git_push(repo: Path) -> None:
    """In the closed-off space (TD-5592), git push leaves the space without an exclude rule;
    a part that stays inside is judged in the space and does not run beside git push outside."""
    gate, session = Gate(repo), Session(str(repo))
    session.boundary_config = BoundaryConfig(sandbox=SandboxSection(enabled=True, auto_allow=True))
    # Inside the space /tmp is its own (in_space=True), so only git push waits.
    assert await gate.told("rm -rf /tmp/scratch; git push", session) == held(["git push"])
    # Even when git push is allowed by a rule, npm test stays inside the space: one by one.
    gate.dispatcher.policy = PolicyConfig(rules=[rule("git push*")])
    assert await gate.told("npm test; git push", session) == ONE_BY_ONE
    assert gate.ran == []
    assert session.bwrap_promised == set()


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
        "nor under another name. Go on with what doesn't rest on it; send, publish or delete "
        "nothing that does."
    )
    asked = "the user's yes, asked at the end of this turn."
    assert held() == HELD == f"Nothing ran: this call waits for {asked}{rest}"
    one = held(["git remote -v"])
    assert one == (
        f"Nothing ran: `git remote -v` waits for {asked} Run the others now without it.{rest}"
    )
    assert len(one.split()) <= 58
    assert held(["./a.sh", "./b.sh", "c | d"]) == (
        f"Nothing ran: `./a.sh`, `./b.sh` and `c | d` wait for {asked} Run the others now without "
        f"them.{rest}"
    )
    assert held(["./a.sh", "./b.sh"], others=False) == (
        f"Nothing ran: `./a.sh` and `./b.sh` wait for {asked}{rest}"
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
        assert [a.arguments["command"] for a in listed(chat)] == ["touch no.txt"]


async def test_a_line_is_one_entry_and_each_part_runs_once(tmp_path: Path, repo: Path) -> None:
    """The person sees and allows the parts that ask, and the rest never runs again for it."""
    line = "ls docs; touch one.txt; cat README.md; touch two.txt && ls; touch three.txt"
    parts = ["touch one.txt", "touch two.txt && ls", "touch three.txt"]
    model = Scripted(
        call("shell", command=line, timeout_secs=300),
        run(line),
        run(parts[2]),
        say("They wait."),
        run(line),
        run(parts[1]),
        run(parts[0]),
        run(line),
        say("Done."),
    )
    async with at_end(tmp_path / "data", repo, model) as (d, chat):
        await chat.add_user_message("Make the files.")
        await ended(chat)
        assert [r.output for r in results(chat)] == [held(parts), held(parts), HELD]
        [entry] = listed(chat)
        assert entry.parts == parts, "each once, however often"
        assert entry.summary == "Run `touch one.txt`"
        assert entry.arguments["command"] == "\n".join(parts), "for a window that has no parts"
        await answer(d, chat, allow=[entry.id])
        await ended(chat, 2)
        note = model.read[-1]
        for part in parts:
            assert note.count(f'"command": "{part}"') == 1, "each is named for itself"
        told = [r.output for r in results(chat)][3:]
        assert told[0] == allowed_alone(parts)
        assert "exit code: 0" in told[1] and (repo / "two.txt").exists()
        assert "exit code: 0" in told[2] and (repo / "one.txt").exists()
        assert told[3] == held(parts[:2]), "those are used up, the third is not"
        assert not (repo / "three.txt").exists()
        assert [e.parts for e in listed(chat)] == [parts[:2]]


async def test_what_waits_already_is_not_shown_twice(tmp_path: Path, repo: Path) -> None:
    """Else one of two answers would be the wrong one."""
    lines = "touch a; ls; touch b", "touch b; touch c", "touch c; ls; touch a", "touch d"
    model = Scripted(*map(run, lines), say("They wait."))
    async with at_end(tmp_path / "data", repo, model) as (_, chat):
        await chat.add_user_message("Make the files.")
        await ended(chat)
        assert [r.output for r in results(chat)][:3] == [
            held(["touch a", "touch b"]),
            held(["touch b", "touch c"], others=False),
            held(["touch c", "touch a"]),
        ]
        shown = [e.parts or [e.arguments["command"]] for e in listed(chat)]
        assert shown == [["touch a", "touch b"], ["touch c"], ["touch d"]]
        assert len({e.id for e in listed(chat)}) == 3


@pytest.mark.parametrize("others", [0, 1, 2])
async def test_card_and_alert_count_the_answers(tmp_path: Path, repo: Path, others: int) -> None:
    """One entry is one answer: "and 2 more" for its commands would promise two more questions."""
    calls = ["touch a; ls; touch b; ls; touch c", *(f"touch other{n}" for n in range(others))]
    model = Scripted(*map(run, calls), say("They wait."))
    async with at_end(tmp_path / "data", repo, model) as (_, chat):
        await chat.add_user_message("Make the files.")
        await ended(chat)
        assert listed(chat)[0].parts == ["touch a", "touch b", "touch c"]
        end = endings(chat)[-1]
        assert end.asks_waiting == len(listed(chat)) == 1 + others
        more = f" and {others} more" if others else ""
        assert [n.text for n in end.needs] == [f"Run `touch a`{more}"]
        assert end.card is not None and end.card.more == others
        alert, first = alert_for(end), "May the agent run touch a?"
        assert alert is not None
        assert alert.text == first + ["", " 1 more thing.", " 2 more things."][others]
        assert not (alert.can_approve or alert.can_deny), "it doesn't show all that a yes is for"


async def test_an_entry_says_the_most_serious_of_its_parts(tmp_path: Path, repo: Path) -> None:
    line = "touch a; ls; rm -rf /srv/data; git push origin main"
    model = Scripted(run(line), say("They wait."))
    async with at_end(tmp_path / "data", repo, model) as (_, chat):
        chat.policy.rules.append(rule("git push*", "ask"))
        await chat.add_user_message("Tidy up.")
        await ended(chat)
        [entry] = listed(chat)
        assert entry.decision_class == "C"
        assert entry.reason == (
            "decision class B requires approval; decision class C requires approval; "
            "policy rule `shell: git push*` → ask"
        )


@pytest.mark.usefixtures("sandboxed")
async def test_an_entry_says_that_one_of_its_parts_runs_outside(tmp_path: Path, repo: Path) -> None:
    model = Scripted(run("touch a; ls; git push"), say("They wait."))
    async with at_end(tmp_path / "data", repo, model) as (_, chat):
        section = SandboxSection(enabled=True, auto_allow=False, exclude=["git push*"])
        chat.boundary_config = BoundaryConfig(sandbox=section)
        await chat.add_user_message("Send it.")
        await ended(chat)
        [entry] = listed(chat)
        assert entry.parts == ["touch a", "git push"]
        assert entry.sandbox is not None and entry.sandbox.outside


async def test_a_no_is_for_all_that_the_entry_shows_and_outlives_a_restart(
    tmp_path: Path, repo: Path
) -> None:
    model = Scripted(
        run("ls docs; touch no.txt; touch neither.txt"),
        say("They wait."),
        run("touch neither.txt"),
        run("touch no.txt"),
        say("Left."),
    )
    async with at_end(tmp_path / "data", repo, model) as (d, chat):
        rows: list[Any] = []
        save = chat.asks.save
        assert save is not None

        async def kept(row: Any) -> None:
            rows.append(json.loads(json.dumps(row)))
            await save(row)

        chat.asks.save = kept
        await chat.add_user_message("Make them.")
        await ended(chat)
        after = HeldAsks(chat)
        after.restore(rows[-1])
        [entry] = listed(chat)
        assert after.waiting == [entry]
        await answer(d, chat, deny=[entry.id])
        await ended(chat, 2)
        assert [r.output for r in results(chat)][1:] == [REFUSED, REFUSED]
        assert listed(chat) == [] and not (repo / "no.txt").exists()
        assert not (repo / "neither.txt").exists()


async def test_a_no_is_for_the_part_alone_too(tmp_path: Path, repo: Path) -> None:
    line = "ls docs; touch no.txt"
    model = Scripted(run(line), say("It waits."), run(line), run("touch no.txt"), say("Left."))
    async with at_end(tmp_path / "data", repo, model) as (d, chat):
        await chat.add_user_message("Make it.")
        await ended(chat)
        await answer(d, chat, deny=[a.id for a in listed(chat)])
        await ended(chat, 2)
        assert codes(chat) == ["ask_held", "approval_denied", "approval_denied"]
        assert results(chat)[1].output == refused_part("touch no.txt")
        assert not (repo / "no.txt").exists() and listed(chat) == []
