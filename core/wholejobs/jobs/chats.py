"""The list of chats and the search in them."""

from typing import Any

from wholejobs import Job, Message, Window, equal, holds, job, say, true, wait


async def _new_chat(window: Window, first: str) -> str:
    """One more chat in the same folder, with its first message answered; its id."""
    chat = await window.ask("new_session", "session_state", session_id=window.chat)
    await window.show(chat["session_id"])
    await window.say(first)
    return window.chat


async def _rows(window: Window) -> list[dict[str, Any]]:
    """The list as the window gets it when it asks, without how many messages a chat has.

    The end of the engine and its start are messages of the chat, too.
    """
    found = (await window.ask("list_sessions", "session_list"))["sessions"]
    return [{name: value for name, value in row.items() if name != "event_count"} for row in found]


def _titles(answer: Message | list[dict[str, Any]]) -> list[str]:
    rows = answer["sessions"] if isinstance(answer, Message) else answer
    return [row["title"] for row in rows]


@job("The list shows each chat under its name, in its order and its folder, also after a restart.")
async def list_of_chats(j: Job) -> None:
    other = j.work.parent / "other"
    other.mkdir()
    long = "Gather the seeds of every tree in the garden and sort them by their weight, please"
    j.model.will(*(say("Yes.") for _ in range(3)), say("One. ", wait("half"), "Two."), say("Here."))
    window = await j.open_chat()
    first = window.chat
    await window.say(f"{long}\nand nothing else")
    second = await _new_chat(window, "  Water   the roses\nat noon")
    third = await _new_chat(window, "Cut the hedge")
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
    await j.start()
    window.chat = first
    await window.connect()
    await window.greet()
    equal(await _rows(window), kept, "the list after a restart")
    state = await window.ask("get_setup_state", "setup_state")
    equal(state["pinned_workspaces"], [str(other)], "the pinned folders after a restart")
    await window.show(first)
    await window.say("Are you there?")
    equal(window.answer(), "Here.", "the answer in a chat of before")
    holds(j.model.calls[-1].text, long, "what the model still knows")


@job(
    "The search finds what was said in any chat, by the beginning of a word, also after a restart."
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
    kitchen = await _new_chat(window, "What is in the marmalade?")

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
    await j.start()
    window.chat = garden
    await window.connect()
    await window.greet()
    await finds("wheelb", (garden, "assistant"))
    await window.show(garden)
    await window.say("Is there another one?")
    equal(len(await search("wheelbarrow")), 1, "a chat is found once, however often it fits")
    await window.ask("delete_session", "session_list", session_id=garden)
    equal(await search("wheelbarrow"), [], "what is found of a deleted chat")
    await finds("oranges", (kitchen, "assistant"))

    # With a broken index the search says so, and the app is there all the same.
    await j.engine.end()
    await window.closed()
    for part in j.data.glob("session_index.db*"):
        part.unlink()
    (j.data / "session_index.db").write_text("no database at all, just text\n" * 40)
    await j.start()
    window.chat = ""
    await window.connect()
    await window.greet()
    found = await window.ask("search_sessions", "session_search_results", query="marmalade")
    equal((found["hits"], found["available"]), ([], False), "a search in a broken index")
    equal([row["session_id"] for row in await _rows(window)], [kitchen], "the list of chats")
