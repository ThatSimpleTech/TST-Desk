"""Shell commands that change the work (TD-5521).

``sed -i`` after the last test run changes the work as ``fs_write`` does. It was
not counted, so a job whose tests passed before the change ended as "Done and
checked".
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, Chat, listed, named, say, shell, write
from tests.test_ending_table import TEST, project
from tstd.job_checks import JobChecks
from tstd.protocol import TodoLoop
from tstd.session import Session
from tstd.shell_edits import line_writes, shell_edits
from tstd.tools.results import ToolResult
from tstd.work_checks import WorkChecks, changed_files, changes_the_work

__all__ = ["project"]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

#: Commands that change a file of the project.
EDITS = [
    "sed -i 's/119/107/' src/total.js",
    "perl -pi -e 's/119/107/' src/total.js",
    "cat > src/total.js <<'JS'\nmodule.exports = (net) => net;\nJS",
    "echo 'x' >> src/total.js",
    "dd if=/tmp/total.js of=src/total.js",
    "gawk -i inplace '{ print }' src/total.js",
    "echo 'x' | tee src/total.js",
    "echo 'x' | sudo tee -a src/total.js > /dev/null",
    "git checkout -q -- src/total.js",
    "git restore src/total.js",
    "git reset --hard HEAD~1",
    "git stash",
    "git stash pop",
    "git switch main",
    "git checkout -b fix origin/main",
    "git -C api checkout -- total.js",
    "git pull --rebase",
    "git apply fix.patch",
    "patch -p1 < fix.patch",
    "cp /tmp/total.js src/total.js",
    "cp /tmp/total.js .",
    "cp -t src /tmp/total.js",
    "mv src/new.js src/total.js",
    "sed 's/a/b/' src/total.js > t.js; mv t.js src/total.js",
    "ln -sf ../shared/total.js",
    "tar -xzf /tmp/src.tgz",
    "tar xf /tmp/src.tar -C src",
    "unzip -o /tmp/src.zip -d src",
    "gunzip data.json.gz",
    "grep -rl net src | xargs sed -i 's/net/gross/'",
    "find src -name '*.js' -exec sed -i 's/net/gross/' {} +",
    "for f in src/*.js; do sed -i 's/net/gross/' \"$f\"; done",
    "cd src && sed -i 's/119/107/' total.js",
    "cd /tmp && cp total.js {root}/src/",
    "cp /tmp/total.js {root}",
    "bash -c \"sed -i 's/119/107/' src/total.js\"",
    'echo x > "$OUT/total.js"',
    # TD-5579: what a group prints, and what a test prints into a file of code.
    "(cat a.js; echo x) > src/total.js",
    "{ cat a.js; echo x; } > src/total.js",
    "(cat a.js; echo x) >> src/total.js 2>/dev/null",
    "npm test > src/total.js",
    "(cd api && npm test) > src/total.js",
    "npm test | tee src/total.js",
]
#: These change nothing that a check looked at.
NO_EDITS = [
    # Files are only removed.
    "rm -f debug.log",
    "rm -rf dist",
    "git rm -q old.js",
    "git clean -fd",
    "mv old.js /tmp/",
    # What is written lies outside the workspace.
    "echo ok > /tmp/x.txt",
    "echo ok | tee /tmp/x.txt",
    "cp -r dist /tmp/site",
    "cp src/total.js ../backup.js",
    "sed -i 's/a/b/' /tmp/x.js",
    "cd /tmp && echo ok > x.txt",
    'T=$(mktemp -d); cp src/total.js "$T/total.js"',
    'T=$(mktemp -d); cd "$T" && echo x > total.js',
    'cp src/total.js "$TMPDIR/"',
    "tar -xzf /tmp/src.tgz -C /tmp",
    "tar -czf /tmp/dist.tgz dist",
    "git -C ../other checkout -- .",
    # The chat's own scratch folder, as with fs_write.
    "cat > .tst/scratch/chat/try.js <<'JS'\nx\nJS",
    "cat > {root}/.tst/scratch/chat/try.js <<'JS'\nx\nJS",
    # What was printed is kept.
    "echo done >> build.log",
    "npm test > test.txt 2>&1",
    "(cd api && npm test) > result.txt",
    "(npm test; npm run lint) 2>&1",
    "npm run build > dist/total.js",
    '(cat a.js; echo x) > "$TMPDIR/total.js"',
    'echo x > ".tst/scratch/chat/$NAME.js"',
    "ls 2>/dev/null",
    # Nothing is written.
    "ls -la",
    "git status",
    "git add -A && git commit -qm 'Fix the total'",
    "git checkout -b fix",
    "git switch -c fix",
    "git stash list",
    "git reset HEAD src/total.js",
    "git restore --staged src/total.js",
    "git apply --check fix.patch",
    "sed -n 1,5p src/total.js",
    "gawk '{ print }' src/total.js",
    "dd if=src/total.js of=/tmp/total.js",
    "dd if=src/total.js | wc -c",
    "tar -tzf /tmp/src.tgz",
    "unzip -l /tmp/src.zip",
    "gunzip -c data.json.gz | head",
    "patch --dry-run -p1 < fix.patch",
]


def _ran(command: str, code: int = 0) -> tuple[str, dict[str, str], ToolResult]:
    output = f"exit code: {code}\n── stdout ──\nok"
    result = ToolResult(tool_call_id="c", name="shell", status="success", output=output)
    return "shell", {"command": command}, result


@pytest.mark.parametrize("command", EDITS)
def test_a_command_that_changes_the_work(command: str, tmp_path: Path) -> None:
    command = command.replace("{root}", str(tmp_path))
    assert changes_the_work("shell", {"command": command}, tmp_path)


def test_a_groups_file_is_named_from_the_folder_it_began_in(tmp_path: Path) -> None:
    """TD-5579: the shell opens it before the `cd` in the group."""
    for command in ("(cd api && cat x.js) > total.js", "bash -c 'cd api; cat x.js' > total.js"):
        assert [w.file for w in line_writes(command, tmp_path).writes] == ["total.js"], command
    assert shell_edits("cd api; (cd src; cat x.js) > total.js", tmp_path).after == ("api/total.js",)


@pytest.mark.parametrize("command", NO_EDITS)
def test_a_command_that_leaves_the_work_as_it_is(command: str, tmp_path: Path) -> None:
    command = command.replace("{root}", str(tmp_path))
    assert not changes_the_work("shell", {"command": command}, tmp_path)


@pytest.mark.parametrize(
    ("commands", "unchecked"),
    [
        (["npm test", "sed -i s/a/b/ x.js"], True),
        (["npm test", "sed -i s/a/b/ x.js", "npm test"], False),
        (["npm test", "sed -i s/a/b/ x.js && npm test"], False),
        (["npm test && sed -i s/a/b/ x.js"], True),
        (["npm run lint && sed -i s/a/b/ x.js && npm test"], False),
        (["npm test", "rm -rf dist"], False),
        (["rm -rf dist && npm test"], False),
        # A file that keeps what the check printed is no edit.
        (["npm test", "npm test | tee out.txt"], False),
        (["npm test", "npm test > out.txt; tail out.txt"], False),
        (["(npm test) > out.txt"], False),
    ],
)
def test_a_check_counts_until_the_next_edit(
    commands: list[str], unchecked: bool, tmp_path: Path
) -> None:
    for kind in (WorkChecks, JobChecks):
        checks = kind(Session(str(tmp_path)))
        checks.track([_ran(command) for command in commands], tmp_path)
        assert (checks.unchecked, checks.last) == (unchecked, None if unchecked else "passed")


@pytest.mark.parametrize(
    ("between", "stands"),
    [
        ("echo done >> build.log", True),
        ("cp -r dist /tmp/site", True),
        ("echo x > .tst/scratch/chat/try.js", True),
        ("npm test && sed -i s/a/b/ x.js && npm run lint", True),
        ("npm run lint && sed -i s/a/b/ x.js", False),
        ("sed -i s/a/b/ x.js", False),
        # Nothing was written, but what the check needs may be gone.
        ("rm src/total.js", False),
    ],
)
def test_a_pass_stands_until_the_work_changes(between: str, stands: bool, tmp_path: Path) -> None:
    """The same check again through a pipe takes nothing back while its pass stands."""
    checks = JobChecks(Session(str(tmp_path)))
    checks.track([_ran(c) for c in ("npm run lint", between, "npm run lint | tail")], tmp_path)
    assert [check.command for check in checks.left] == ([] if stands else ["npm run lint | tail"])


def test_a_document_written_by_a_command_is_checked_by_reading_it(tmp_path: Path) -> None:
    checks = JobChecks(Session(str(tmp_path)))
    checks.track([_ran("cat > PLAN.md <<'EOF'\n# Plan\nEOF")], tmp_path)
    assert checks.unchecked
    read = ToolResult(tool_call_id="r", name="fs_read", status="success", output="# Plan")
    checks.track([("fs_read", {"path": "PLAN.md"}, read)], tmp_path)
    assert not checks.unchecked


# ── The loop and the ending ──────────────────────────────────────────────


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    yield chat
    await chat.close()


def _kept_by_git(root: Path, *files: str) -> None:
    who = ["-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    for args in (["init"], ["add", *files], ["commit", "-m", "x"]):
        _git(root, *who, *args)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _rounds(chat: Chat) -> int:
    events = chat.session.event_log.all_events
    return sum(isinstance(e, TodoLoop) and e.kind == "review_started" for e in events)


BREAKS = "sed -i 's/x/y/' notes.py"
JOB = [
    listed(("Fix the total", "in_progress"), goal=GOAL),
    write(),
    shell(TEST),
    listed(("Fix the total", "done"), goal=GOAL),
]


async def test_an_edit_after_the_last_pass_starts_another_round(chat: Chat) -> None:
    ended = await chat.send(
        "Fix the total.", *JOB, say("Fixed."), shell(TEST), shell(BREAKS), say("Tidied up.")
    )
    assert _rounds(chat) == 2
    assert (ended.outcome, named(ended)) == ("unchecked", [("changed", "notes.py")])


async def test_a_pass_after_the_edit_is_what_counts(chat: Chat) -> None:
    first = [say("Fixed."), shell(BREAKS), shell(TEST), say("Tidied up.")]
    ended = await chat.send("Fix the total.", *JOB, *first, shell(TEST), say("All good."))
    assert _rounds(chat) == 2
    assert ended.outcome == "checked"


async def test_an_edit_after_the_last_pass_in_the_last_round(project: Path) -> None:
    chat = Chat(project, review_rounds=1)
    ended = await chat.send(
        "Fix the total.", *JOB, say("Fixed."), shell(TEST), shell(BREAKS), say("Tidied up.")
    )
    await chat.close()
    assert (ended.outcome, _rounds(chat)) == ("unchecked", 1)


async def test_an_edit_after_the_last_pass_with_the_loop_off(project: Path) -> None:
    chat = Chat(project, mode="off")
    ended = await chat.send("Fix the total.", write(), shell(TEST), shell(BREAKS), say("Fixed."))
    await chat.close()
    assert ended.outcome == "unchecked"


@pytest.mark.parametrize("command", ["rm -f debug.log", "echo ok > {elsewhere}"])
async def test_a_command_that_leaves_the_work_alone_takes_nothing_back(
    chat: Chat, command: str, tmp_path: Path
) -> None:
    after = shell(command.replace("{elsewhere}", str(tmp_path / "x.txt")))
    ended = await chat.send(
        "Fix the total.", *JOB, say("Fixed."), shell(TEST), after, say("Tidied up.")
    )
    assert (ended.outcome, _rounds(chat)) == ("checked", 1)


@pytest.mark.parametrize(
    ("command", "gone"),
    [
        ("rm notes.py", "notes.py"),
        ("rm -r src", "src"),
        ("git rm -q src/tax.py", "src/tax.py"),
        ("mv notes.py /tmp/none/../", "notes.py"),
        ("rm notes.py out.txt", "notes.py"),
        # git does not keep these, or they are still there.
        ("rm out.txt", None),
        ("rm -r dist", None),
        ("git rm -q --cached notes.py", None),
        ("rm none.py", None),
    ],
)
async def test_a_file_of_the_work_that_is_gone_after_the_last_pass(
    project: Path, command: str, gone: str | None
) -> None:
    """What git keeps is work: the pass was one with it (TD-5580). Clearing up is no edit."""
    for file in ("notes.py", "src/tax.py", "out.txt", "dist/app.js"):
        (project / file).parent.mkdir(exist_ok=True)
        (project / file).write_text("x", encoding="utf-8")
    _kept_by_git(project, "notes.py", "src")
    chat = Chat(project, mode="off")
    write_and_test = [write("y", "page.py"), shell(TEST)]
    command = command.replace("/tmp/none/../", str(project.parent))
    ended = await chat.send("Fix the total.", *write_and_test, shell(command), say("Fixed."))
    await chat.close()
    expected = ("checked", []) if gone is None else ("unchecked", [("changed", gone)])
    assert (ended.outcome, named(ended)) == expected


async def test_a_helpers_branch_merged_after_the_last_pass(project: Path) -> None:
    """A helper in the background writes on a branch of its own (TD-5299), so its files are
    in the work once the agent merges them. That is a change like any other (TD-5580)."""
    (project / "notes.py").write_text("x", encoding="utf-8")
    _kept_by_git(project, "notes.py")
    who = ["-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    _git(project, "checkout", "-q", "-b", "helper")
    (project / "notes.py").write_text("y", encoding="utf-8")
    _git(project, *who, "commit", "-qam", "helped")
    _git(project, "checkout", "-q", "-")
    chat = Chat(project, mode="off")
    write_and_test = [write("y", "page.py"), shell(TEST)]
    merged = shell("git merge -q helper")
    ended = await chat.send("Fix the total.", *write_and_test, merged, say("Fixed."))
    await chat.close()
    assert (ended.outcome, named(ended)) == ("unchecked", [("changed", "the project folder")])


@pytest.mark.parametrize(
    ("name", "arguments", "files"),
    [
        ("fs_write", {"path": "src/a.js", "content": "x"}, {"src/a.js"}),
        ("fs_edit", {"path": "./src/../a.js", "old": "x", "new": "y"}, {"a.js"}),
        ("fs_read", {"path": "a.js"}, set()),
        ("shell", {"command": "sed -i s/x/y/ a.js && npm test"}, {"a.js"}),
        ("shell", {"command": "cd src && echo x > a.js"}, {"src/a.js"}),
        ("shell", {"command": "mv a.js b.js"}, {"a.js", "b.js"}),
        ("shell", {"command": "rm a.js"}, {"a.js"}),
        ("shell", {"command": "npm test > /tmp/out.txt"}, set()),
        ("shell", {"command": "cat a.js"}, set()),
    ],
)
def test_the_files_a_call_changes(
    name: str, arguments: dict[str, str], files: set[str], tmp_path: Path
) -> None:
    (tmp_path / "a.js").write_text("x", encoding="utf-8")
    found = changed_files(name, arguments, tmp_path)
    assert found == {str(tmp_path / file) for file in files}
