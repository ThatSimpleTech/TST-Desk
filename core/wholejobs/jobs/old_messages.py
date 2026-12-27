"""A chat with a past: what a window gets that opens it late, or in the middle of an answer."""

from wholejobs import WOKEN, Job, Way, Window, equal, holds, job, say, true, wait

#: More than the 10,000 messages a chat keeps as shipped.
NUMBERS = [f"{number} " for number in range(11_000)]
#: What has no message any more. The long answer has: it goes on into what is left.
TOLD = [
    ("user", "What did I plant?"),
    ("assistant", "Tulips, near the gate."),
    ("user", "Count very far."),
]


@job(
    "A chat too long to keep whole opens with its rest, and with its beginning as plain text.",
    may_swap=WOKEN,
)
async def long_chat_opens(j: Job) -> None:
    j.model.will(
        say("Tulips, near the gate."),
        say(*NUMBERS),
        say("Here.", asked="Are you there?"),
    )
    window = await j.open_chat()
    chat = window.chat
    await window.say("What did I plant?")
    await window.say("Count very far.")
    equal(window.answer(), "".join(NUMBERS), "the long answer")
    last = window.last_seq()

    async def opens(late: Window) -> None:
        """A new window gets what is left of the messages, and before it what they were."""
        await late.show(chat)
        kinds = [m["type"] for m in late.messages if m.get("session_id") == chat]
        equal(kinds[:2], ["log_trimmed", "conversation_history"], "what comes first")
        (cut,) = late.all("log_trimmed")
        first = late.of_chat()[0]["seq"]
        equal((cut["requested_from_seq"], cut["earliest_seq"]), (1, first), "what is told")
        true(first > 1_000, "nothing has left the messages: the chat was too short")
        (past,) = late.all("conversation_history")
        texts = [(message["role"], message["text"]) for message in past["messages"]]
        equal(texts, TOLD, "the beginning as plain text")
        equal((past["user_turns"], past["truncated"]), (2, False), "the questions before it")
        equal(late.all("replay_done")[0]["seq"], late.last_seq(), "the end of what was")

    await opens(await j.window())
    # From the middle on: the rest and no more. A client that knows of no extras gets none.
    middle = await j.window()
    await middle.show(chat, last - 4)
    equal([m["seq"] for m in middle.of_chat()], list(range(last - 4, last + 1)), "the rest")
    equal(middle.all("log_trimmed"), [], "what is told when nothing is missing")
    plain = await j.line(Way(features=()))
    await plain.greet()
    plain.chat = chat
    await plain.send("attach", session_id=chat, from_seq=1)
    await plain.ask("list_sessions", "session_list")
    equal(plain.last_seq(), last, "the last message for a client that knows of no extras")
    equal(plain.all("conversation_history") + plain.all("replay_done"), [], "the extras for it")

    # What has left the messages is still found, and all is the same after a restart.
    found = await window.ask("search_sessions", "session_search_results", query="tulips")
    equal([hit["session_id"] for hit in found["hits"]], [chat], "the chats with tulips")
    await j.engine.end()
    await window.closed()
    lines = (j.data / "sessions" / chat / "events.jsonl").read_text().splitlines()
    true(len(lines) <= 10_000, f"the chat's file has {len(lines)} messages")
    await j.start_again(window)
    again = await j.window()
    await opens(again)
    await again.say("Are you there?")
    equal(again.answer(), "Here.", "the next answer")
    holds(j.model.calls[-1].text, "Tulips, near the gate.", "what the model still knows")


@job(
    "A window that opens a chat while the model is answering gets every message of it.",
    known_fault={
        "'One. Three.' instead of 'One. Two. Three.'": "What comes while the engine still sends "
        "the chat's past to a window is never sent to it: the news begins with the number of the "
        "moment, and not with the one after the past. In every run, because here the window reads "
        "its past slowly. A fast one meets it, too: 1 of 3 openings right after a start."
    },
)
async def window_comes_into_an_answer(j: Job) -> None:
    past = [f"{number} " + "z" * 60_000 for number in range(100)]
    j.model.will(
        say(*past, "\nOne. ", wait("in the past"), "Two. ", wait("in the present"), "Three.")
    )
    window = await j.open_chat()
    await window.write("Write very much.")
    await window.sees("One. ")
    # Not compressed, so that the past fills the line and the engine is not done with it.
    late = await j.line(Way(compressed=False))
    await late.greet()
    late.hold()
    late.chat = window.chat
    await late.send("attach", session_id=window.chat, from_seq=1)
    await late.unread(20_000)
    j.model.go_on("in the past")
    await window.sees("Two. ")
    late.read_on()
    await late.wait("replay_done")
    j.model.go_on("in the present")
    await window.end()
    await late.end()
    equal(late.answer().split("\n")[-1], "One. Two. Three.", "the end of the answer in it")
    equal(late.answer(), window.answer(), "the answers in both windows")
