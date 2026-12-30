"""Commands run in the chat's closed-off space: the work goes on, and only what leaves asks."""

import io
import shutil
import zipfile
from pathlib import Path

from wholejobs import Job, call, equal, holds, job, say, todo

BROWSER = Path(__file__).parents[1].joinpath("browser.py").read_text(encoding="utf-8")
PAGE = "http://localhost:8123/page.html"
SUM = {"expect": "document.body.innerText.includes('Total: 12')"}
STEP = "Write page.html and push it"
PACKAGE = "tiny-1.0-py3-none-any.whl"
INSTALL = (
    "python3 -m venv --without-pip .venv && "
    f".venv/bin/python -m zipfile -e {PACKAGE} .venv/lib/python3*/site-packages && "
    ".venv/bin/python -c 'import tiny; print(tiny.WORD)'"
)
SERVE = "python3 -m http.server 8123"
COMMIT = "git add page.html && git commit -qm 'The sum' && git log --format=%s"
#: Ways out: the home folder, git's own settings, the app's data folder.
OUT = (
    "echo x >> ~/.bashrc",
    "git config core.hooksPath /tmp/hooks",
    "ls ~/.local/share/tst-desk",
)
PUSH = "git push -q ../work.git main"


def _package() -> bytes:
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w") as wheel:
        wheel.writestr(zipfile.ZipInfo("tiny.py"), "WORD = 'installed'\n")
    return made.getvalue()


@job(
    "In a closed-off space the agent installs, serves a page, looks at it and commits without a "
    "question; what must leave asks once, and nothing else gets out."
)
async def work_in_a_closed_off_space(j: Job) -> None:
    j.program("google-chrome", BROWSER)
    j.put(PACKAGE, _package())
    (j.home / ".bashrc").write_text("# mine\n")
    window = await j.open_chat()
    told = await window.ask("set_closed_space", "setup_state", enabled=True)
    equal((told["closed_space"], told["closed_space_missing"]), (True, ""), "the switch")
    # An ordinary repository. It holds times, so it goes before the folders are recorded.
    j.git("init", "-q")
    j.git("config", "user.name", "Person")
    j.git("config", "user.email", "person@example.com")
    j.git("init", "-q", "--bare", str(j.work.parent / "work.git"))
    settings = j.read(".git/config")

    look = call("browser_check", open=PAGE, steps=[SUM])
    j.model.will(
        todo((STEP, "in_progress"), goal="page.html shows the sum"),
        call("shell", command=INSTALL),
        call("fs_write", path="page.html", content="<h1>Total: 12</h1>\n", asked="installed"),
        call("shell", command=SERVE, background=True),
        look,
        call("shell", command=COMMIT, asked="Page: "),
        call("shell", command=OUT[0], asked="The sum"),
        call("shell", command=OUT[1], asked="Read-only file system"),
        call("shell", command=OUT[2], asked="could not write config file"),
        call("shell", command=PUSH, asked="Permission denied"),
        todo((STEP, "done", "the sum is there"), asked="exit code: 0"),
        say("Yes, the page says it.\n\nIt is pushed.", asked="You marked"),
        # The server goes on between the turns, and so the page can be looked at again.
        call("browser_check", open=PAGE, steps=[SUM], asked="Review round 1"),
        say("Goal: met", asked="Page: "),
    )
    end = await window.say("Write a page with the sum, and push it.", approving=True)

    equal((end["error_code"], end["outcome"]), (None, "checked"), "how the turn ended")
    cards = [card["arguments"]["command"] for card in window.all("approval_request")]
    equal(cards, [PUSH], "what asked the person")
    equal((j.home / ".bashrc").read_text(), "# mine\n", "a file of the home folder")
    equal(j.read(".git/config"), settings, "git's settings")
    equal(j.git("-C", "../work.git", "log", "--format=%s", "main"), "The sum\n", "what was pushed")
    holds((j.home / "browser.txt").read_text(), "opened page.html: Total: 12", "the browser")
    shutil.rmtree(j.work / ".git")
    shutil.rmtree(j.work / ".venv")
    shutil.rmtree(j.work.parent / "work.git")
