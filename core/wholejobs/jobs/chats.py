"""The list of chats and the search in them."""

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

from wholejobs import KEY, WOKEN, Job, Message, Window, equal, holds, job, say, true, wait


async def _rows(window: Window) -> list[dict[str, Any]]:
    """The list as the window gets it when it asks, without how many messages a chat has.

    The end of the engine and its start are messages of the chat, too.
    """
    found = (await window.ask("list_sessions", "session_list"))["sessions"]
    return [{name: value for name, value in row.items() if name != "event_count"} for row in found]


def _titles(answer: Message | list[dict[str, Any]]) -> list[str]:
    rows = answer["sessions"] if isinstance(answer, Message) else answer
    return [row["title"] for row in rows]


@job(
    "The list shows each chat under its name, in its order and its folder, also after a restart.",
    may_swap=WOKEN,
)
async def list_of_chats(j: Job) -> None:
    other = j.work.parent / "other"
    other.mkdir()
    long = "Gather the seeds of every tree in the garden and sort them by their weight, please"
    j.model.will(*(say("Yes.") for _ in range(3)), say("One. ", wait("half"), "Two."), say("Here."))
    window = await j.open_chat()
    first = window.chat
    await window.say(f"{long}\nand nothing else")
    second = await window.new_chat()
    await window.say("  Water   the roses\nat noon")
    third = await window.new_chat()
    await window.say("Cut the hedge")
    rows = await _rows(window)
    equal([row["session_id"] for row in rows], [third, second, first], "last used comes first")
    names = ["Cut the hedge", "Water the roses", long[:60]]
    equal(_titles(rows), names, "the names of the chats")

    async def change(kind: str, chat: str, **fields: object) -> Message:
        return await window.ask(kind, "session_list", session_id=chat, **fields)

    answer = await change("rename_session", first, title="Seeds")
    equal(_titles(answer), ["Seeds", "Cut the hedge", "Water the roses"], "after a new name")
    answer = await change("rename_session", second, title="Roses")
    answer = await change("rename_session", second, title="")
    equal(_titles(answer)[0], "Water the roses", "the name after an empty one was given")
    answer = await change("set_session_star", first)
    equal(_titles(answer), ["Seeds", "Water the roses", "Cut the hedge"], "a star goes first")
    answer = await change("archive_session", second)
    equal([row["archived"] for row in answer["sessions"]], [False, True, False], "filed away")
    answer = await change("move_session", third, workspace_path=str(other))
    folders = [row["workspace_path"] for row in answer["sessions"]]
    equal(folders, [str(j.work), str(other), str(j.work)], "the folders after a move")
    pins = await window.ask("set_workspace_pin", "setup_state", path=str(other), pinned=True)
    equal(pins["pinned_workspaces"], [str(other)], "the folders that are pinned")
    for kind, fields in (
        ("rename_session", {"title": "x"}),
        ("set_session_star", {}),
        ("archive_session", {}),
        ("move_session", {"workspace_path": str(other)}),
        ("delete_session", {}),
    ):
        await window.send(kind, session_id="nobody", **fields)
        equal((await window.wait("error"))["code"], "session_not_found", f"{kind} of no chat")

    # A chat that works cannot be thrown away; one that rests is gone for good.
    await window.write("How far are you?")
    await window.sees("One. ")
    await window.send("delete_session", session_id=third)
    equal((await window.wait("error"))["code"], "session_busy", "deleting a chat that works")
    true((await _rows(window))[1]["busy"], "the list does not say that the chat works")
    j.model.go_on("half")
    await window.end()
    true((j.data / "sessions" / second).is_dir(), "the chat has no folder of its own")
    answer = await change("delete_session", second)
    equal(_titles(answer), ["Seeds", "Cut the hedge"], "after one was thrown away")
    true(not (j.data / "sessions" / second).exists(), "the deleted chat's folder is still there")
    await window.send("attach", session_id=second)
    equal((await window.wait("error"))["code"], "session_not_found", "opening the deleted chat")

    # Quit and started again: nothing has moved, and nobody's use of a chat was made up.
    kept = await _rows(window)
    await j.engine.end()
    await window.closed()
    window.chat = first
    await j.start_again(window)
    equal(await _rows(window), kept, "the list after a restart")
    state = await window.ask("get_setup_state", "setup_state")
    equal(state["pinned_workspaces"], [str(other)], "the pinned folders after a restart")
    await window.show(first)
    await window.say("Are you there?")
    equal(window.answer(), "Here.", "the answer in a chat of before")
    holds(j.model.calls[-1].text, long, "what the model still knows")


@job("A chat's name is the first sixty letters of its first line, whatever they are written in.")
async def names_in_every_script(j: Job) -> None:
    lines = [
        "Собери семена каждого дерева в саду и разложи их по весу, пожалуйста, до вечера",
        "庭のすべての木の種を集めて、重さの順に並べてください。" * 3,
        "Grüße an die Gärtnerin, die für Öl, Ähren und Übermut in den Körben sorgt: danke schön!",
    ]
    j.model.will(*(say("Yes.") for _ in lines))
    window = await j.open_chat()
    for number, line in enumerate(lines):
        if number:
            await window.new_chat()
        await window.say(line)
    names = [line[:60] for line in reversed(lines)]
    equal(_titles(await _rows(window)), names, "the names of the chats")


@job("Nothing that was said in a deleted chat is left in the data folder.")
async def deleted_chat_leaves_nothing(j: Job) -> None:
    j.model.will(say("Under the third pot."), say("Yes."))
    window = await j.open_chat()
    gone = window.chat
    await window.say("A question.\nWhere does the key to the shed lie?")
    await window.new_chat()
    await window.say("Is the gate shut?")
    await window.ask("delete_session", "session_list", session_id=gone)
    await j.engine.end()
    await window.closed()
    rows = [
        row
        for path in sorted(j.data.glob("*.db"))
        for row in sqlite3.connect(f"file:{path}?mode=ro", uri=True).iterdump()
    ]
    true(any("Is the gate shut?" in row for row in rows), "the other chat is in no database")
    for words in ("key to the shed", "Under the third pot."):
        equal([row for row in rows if words in row], [], "the rows with words of the deleted chat")
        equal(j.files_with(words), [], "the files with words of the deleted chat")


@job(
    "A chat with a copy of the project for itself takes it along when it is deleted, but no work.",
    may_swap={
        "worktree_state.note": "The copy is made ready while the chat is opened. That it is ready "
        "is told before or after the word that the chat works in it."
    },
)
async def deleted_chat_takes_its_copy(j: Job) -> None:
    j.put("beds.txt", "tulips\n")
    j.repository()
    j.model.will(say("Tulips."), say("Roses."))
    window = await j.window()
    await window.add_model(KEY)

    def copies() -> dict[str, str]:
        """The project's own folder and its worktrees: the branch of each, as git knows them."""
        told = j.git("worktree", "list", "--porcelain").strip().split("\n\n")
        rows = [dict(line.partition(" ")[::2] for line in one.split("\n")) for one in told]
        return {row["worktree"]: row["branch"] for row in rows}

    async def chat_with_a_copy() -> tuple[str, Path, str]:
        """A new chat with a worktree of its own: its id, the worktree's folder and its branch."""
        before = copies()
        await window.send("open_workspace", path=str(j.work), worktree=True)
        await window.show(str((await window.wait("session_state"))["session_id"]))
        ((folder, branch),) = copies().items() - before.items()
        return window.chat, Path(folder), branch

    chat, folder, branch = await chat_with_a_copy()
    true(folder.is_relative_to(j.data), f"the copy is not in the app's folder but in {folder}")
    await window.say("What grows here?")
    changed, kept, its_branch = await chat_with_a_copy()
    await window.say("And there?")
    (kept / "beds.txt").write_text("roses\n")
    for each in (chat, changed):
        await window.ask("delete_session", "session_list", session_id=each)
    # What is there to be lost stays, folder and branch. The other copy is gone without a trace.
    equal((kept / "beds.txt").read_text(), "roses\n", "what was changed in the second copy")
    true(not folder.exists(), "the folder of the deleted chat's copy is still there")
    true(str(folder) not in copies(), "git still knows the copy of the deleted chat")
    left = j.git("for-each-ref", "--format=%(refname)", "refs/heads").split()
    equal(left, ["refs/heads/main", its_branch], "the branches that are left")
    true(branch not in left, "the branch of the deleted chat's copy is still there")
    equal(j.read("beds.txt"), "tulips\n", "the project")


@job("Of the chats with a word the one that is about it stands first, not the newest or oldest.")
async def best_find_comes_first(j: Job) -> None:
    much = " ".join(f"The {n}th bed is dug, and the path beside it swept." for n in range(1, 60))
    j.model.will(say("Yes."), say("Yes."), say("Yes."))
    window = await j.open_chat()
    first = window.chat
    await window.say("Marmalade, more marmalade!")
    middle = await window.new_chat()
    await window.say(f"{much} Marmalade is on the table, the wheelbarrow in the shed. {much}")
    last = await window.new_chat()
    await window.say("Wheelbarrow, old wheelbarrow!")
    for word, chats in (("marmalade", [first, middle]), ("wheelbarrow", [last, middle])):
        found = await window.ask("search_sessions", "session_search_results", query=word)
        equal([hit["session_id"] for hit in found["hits"]], chats, f"the chats with {word!r}")


@job(
    "The search finds what was said in any chat, by the beginning of a word, also after a restart.",
    may_swap=WOKEN,
)
async def search_in_chats(j: Job) -> None:
    j.model.will(
        say("The gard", "ener has a wheel", "barrow."),
        say("Marmalade needs oranges."),
        say("A second wheelbarrow stands in the shed."),
    )
    window = await j.open_chat()
    garden = window.chat
    await window.say("Who helps in the garden?")
    kitchen = await window.new_chat()
    await window.say("What is in the marmalade?")

    async def search(query: str) -> list[tuple[str, str, str]]:
        found = await window.ask("search_sessions", "session_search_results", query=query)
        equal((found["query"], found["available"]), (query, True), "the search")
        return [(hit["session_id"], hit["role"], hit["snippet"]) for hit in found["hits"]]

    async def finds(query: str, *chats: tuple[str, str]) -> None:
        hits = await search(query)
        equal([hit[:2] for hit in hits], list(chats), f"the chats found for {query!r}")
        for hit in hits:
            holds(hit[2].lower(), query.split()[0].lower(), "the words around it")

    # A word that came in two pieces of an answer is one word.
    await finds("gardener", (garden, "assistant"))
    await finds("wheelb", (garden, "assistant"))
    await finds("MARMAL", (kitchen, "assistant"))
    await finds("oranges marmalade", (kitchen, "assistant"))
    await finds("helps", (garden, "user"))
    equal(await search("submarine"), [], "what is found for a word nobody said")
    equal(await search('"((*'), [], "what is found for signs alone")

    await j.engine.end()
    await window.closed()
    window.chat = garden
    await j.start_again(window)
    await finds("wheelb", (garden, "assistant"))
    await window.show(garden)
    await window.say("Is there another one?")
    equal(len(await search("wheelbarrow")), 1, "a chat is found once, however often it fits")
    await window.ask("delete_session", "session_list", session_id=garden)
    equal(await search("wheelbarrow"), [], "what is found of a deleted chat")
    await finds("oranges", (kitchen, "assistant"))

    # A broken index is made anew from the chats, and the app is there all the same.
    await j.engine.end()
    await window.closed()
    for part in j.data.glob("session_index.db*"):
        part.unlink()
    (j.data / "session_index.db").write_text("no database at all, just text\n" * 40)
    window.chat = ""
    await j.start_again(window)
    async with asyncio.timeout(60):  # the chats are read into it beside the window
        names = j.files_with("Marmalade")
        while not any("session_index" in name for name in names):
            await asyncio.sleep(0.05)
            names = j.files_with("Marmalade")
    await finds("marmalade", (kitchen, "assistant"))
    equal(await search("wheelbarrow"), [], "what the new index finds of a deleted chat")
    equal([row["session_id"] for row in await _rows(window)], [kitchen], "the list of chats")
