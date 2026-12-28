"""What one window changes in the list of chats, the other windows show, too, without asking."""

from collections.abc import Callable
from typing import Any

from wholejobs import Job, JobFailed, Message, equal, job, say

Fits = Callable[[Message], bool]


def _not_told(what: str) -> dict[str, str]:
    """The mark of one of the six jobs below: each is mended, and its mark taken away, alone."""
    return {
        f"the other window is not told of {what}": "Only the window that made the change gets the "
        "new list, so another one shows an old name, a chat that is gone, or none for a new one, "
        "until it asks. Seen for all six changes in every run."
    }


async def _changed(j: Job, what: str, kind: str, answer: str, fits: Fits, **fields: Any) -> None:
    """One window makes this change, and another one, which asks for nothing, shows it, too."""
    j.model.will(say("Hello."))
    first = await j.open_chat()
    await first.say("Hello.")
    second = await j.window()
    await second.show(first.chat)
    # What happens the moment a chat opens may be lost, which is not what these jobs are about:
    # see plan-switch-at-opening.
    await second.ask("list_sessions", "session_list")
    if kind != "set_workspace_pin":
        fields["session_id"] = first.chat
    await first.send(kind, **fields)
    if kind == "new_session":  # its own window gets the chat, and asks for the list
        await first.wait("session_state")
        await first.send("list_sessions")
    await first.wait(answer, fits=fits)
    try:
        await second.wait(answer, fits=fits, seconds=10)
    except JobFailed as e:
        raise JobFailed(f"the other window is not told of {what}: {e}") from e


@job(
    "A new name given to a chat in one window stands in the others.",
    known_fault=_not_told("a new name"),
)
async def new_name_reaches_all_windows(j: Job) -> None:
    await _changed(
        j,
        "a new name",
        "rename_session",
        "session_list",
        lambda m: bool(m["sessions"][0]["title"] == "Garden"),
        title="Garden",
    )


@job("A star given to a chat in one window stands in the others.", known_fault=_not_told("a star"))
async def star_reaches_all_windows(j: Job) -> None:
    await _changed(
        j, "a star", "set_session_star", "session_list", lambda m: bool(m["sessions"][0]["starred"])
    )


@job(
    "A chat filed away in one window is filed away in the others.",
    known_fault=_not_told("a chat filed away"),
)
async def chat_filed_away_reaches_all_windows(j: Job) -> None:
    await _changed(
        j,
        "a chat filed away",
        "archive_session",
        "session_list",
        lambda m: bool(m["sessions"][0]["archived"]),
    )


@job(
    "A folder pinned in one window is pinned in the others.",
    known_fault=_not_told("a pinned folder"),
)
async def pinned_folder_reaches_all_windows(j: Job) -> None:
    folder = str(j.work)
    await _changed(
        j,
        "a pinned folder",
        "set_workspace_pin",
        "setup_state",
        lambda m: bool(m["pinned_workspaces"] == [folder]),
        path=folder,
        pinned=True,
    )


@job(
    "A chat begun in one window stands in the lists of the others.",
    known_fault=_not_told("a new chat"),
)
async def new_chat_reaches_all_windows(j: Job) -> None:
    await _changed(
        j, "a new chat", "new_session", "session_list", lambda m: len(m["sessions"]) == 2
    )


@job(
    "A chat thrown away in one window is gone in the others.",
    known_fault=_not_told("a chat thrown away"),
)
async def chat_thrown_away_reaches_all_windows(j: Job) -> None:
    await _changed(
        j, "a chat thrown away", "delete_session", "session_list", lambda m: not m["sessions"]
    )


@job("A window that shows a chat another one throws away is told, and can write nothing in it.")
async def chat_thrown_away_ends_everywhere(j: Job) -> None:
    j.model.will(say("Hello."))
    first = await j.open_chat()
    await first.say("Hello.")
    second = await j.window()
    await second.show(first.chat)
    await second.ask("list_sessions", "session_list")
    await first.send("delete_session", session_id=first.chat)
    await second.wait("session_state", state="cancelled")
    await first.wait("session_list", fits=lambda m: not m["sessions"])  # now it is gone
    await second.write("Is anybody here?")
    refused = await second.wait("error")
    equal(refused["code"], "session_not_found", "writing in the deleted chat")
