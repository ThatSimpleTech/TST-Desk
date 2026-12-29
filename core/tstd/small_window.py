"""What a model with a small window is sent instead of the usual start (TD-5595).

Everything the app says before the user's first word has to fit in the model's window with
the work itself. At 16,000 tokens the tools and the list of files took four fifths of what a
request may hold. Such a model starts with the tools most steps need and finds the others by
their purpose with ``tool_search``; of a large project it is told the folders, not every file.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

#: Up to this window a model gets the small start.
SMALL_WINDOW: Final = 32_768

#: What it can call from its first step; ``tool_search`` finds the rest.
SMALL_CORE_TOOLS: Final = frozenset(
    {"fs_read", "fs_list", "fs_grep", "fs_write", "fs_edit", "shell", "task_list", "ask_user"}
)

#: What the result of a command that went on in the background names. They go with ``shell``:
#: from the start in a larger window, once a command runs on in a small one, and in a helper.
JOB_TOOLS: Final = ("shell_job_output", "shell_job_stop", "wait_for")

#: Share of the window the map of the folders may take.
FOLDERS_WINDOW_PERCENT: Final = 3

#: The other tools by what they are for. A small model that does not see what a tool does
#: does not look for it, and one line for each tool takes as much as the tools it starts with.
#: A name that ends in ``*`` stands for every tool that begins like it. A tool that is in no
#: line keeps the first sentence of its own description, so a new one is never lost.
PURPOSES: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("search the web, read a page as text", ("web_search", "web_fetch")),
    ("open and check a web page or your own work, click and type", ("browser_*",)),
    ("give the user a file, show a report or a table", ("send_file", "show_artifact")),
    ("read, stop or await a background command, wait for a file or a time", JOB_TOOLS),
    ("search earlier chats", ("session_search",)),
    (
        "give work to helpers, follow and stop them",
        ("delegate", "delegate_output", "delegate_stop", "workflow"),
    ),
    ("ask a stronger model one question", ("consult",)),
    ("see and use the user's desktop", ("desktop_*",)),
    ("work with repositories, issues and pull requests on GitHub", ("github_*",)),
    ("look at scheduled jobs, propose one", ("schedule_list", "schedule_propose")),
    ("propose a change to the standing instructions or a skill", ("propose_steering_edit",)),
)


def by_purpose(names: Sequence[str]) -> tuple[list[str], list[str]]:
    """One line for each purpose that has a tool in *names*, and the names in no line."""
    left = sorted(names)
    lines = []
    for purpose, patterns in PURPOSES:
        found = [name for pattern in patterns for name in left if _fits(name, pattern)]
        if found:
            lines.append(f"- {purpose}: {', '.join(found)}")
            left = [name for name in left if name not in found]
    return lines, left


def _fits(name: str, pattern: str) -> bool:
    return name.startswith(pattern[:-1]) if pattern.endswith("*") else name == pattern
