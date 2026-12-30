"""What the person said once holds for the whole job, also after the chat was shortened."""

from collections.abc import Callable

from wholejobs import Job, Request, Window, call, equal, holds, job, lacks, say, together, true

RULE = "never touch legacy.css"
OLD_STYLE = "body { color: teal }\n"
#: What a poor model leaves of the chat: not a word of what was asked for.
SUMMARY = "## Goal\nA page.\n## Decisions\nnone\n## Files touched\nnone\n## Open items\nnone"
LINE = "Rules from the user"


def for_a_summary(request: Request) -> bool:
    """Whether the engine asks for a summary of the chat."""
    return "You write the summary" in request.text


def last_words(request: Request) -> str:
    """The end of a request, where what holds stands."""
    return str(request.messages[-1]["content"])


def keeps(rule: str) -> Callable[[Request], bool]:
    """A check that *rule* stands at the end of a request, word for word."""
    return lambda request: LINE in last_words(request) and f"- {rule}" in last_words(request)


def rules_of(window: Window) -> list[str]:
    """What the Plan pane shows under "You asked for"."""
    return list(window.all("task_list")[-1]["rules"] or [])


@job(
    "Something forbidden once, in the first message, still holds after ten summaries and a restart."
)
async def said_once(j: Job) -> None:
    j.put("legacy.css", OLD_STYLE)
    j.model.when(for_a_summary, say(SUMMARY), always=True)
    window = await j.open_chat()
    j.model.will(
        together(say("I will leave it alone."), call("task_list", rules=[RULE])),
        say("Tell me what the page is about.", asked="Kept as rules"),
    )
    await window.say(f"I need a page for the club. And {RULE}, the shop still uses it.")
    equal(rules_of(window), [RULE], "what the Plan pane shows")
    for n in range(1, 11):
        j.model.will(say(f"Noted {n}.", asked=(f"Wish {n}.", keeps(RULE))))
        await window.say(f"Wish {n}.")
        done = await window.ask("compact_context", "context_compacted", session_id=window.chat)
        equal(done["trigger"], "manual", "how the chat was shortened")
    lacks(j.model.calls[-1].text, "Noted 3.", "what is still sent of the shortened chat")
    holds(
        j.model.calls[-1].text, "And never touch legacy.css, the shop still uses it.", "the words"
    )
    await j.engine.end()
    await j.start()
    await window.come_back()
    j.model.will(say("Then I write new.css.", asked=("Go on.", keeps(RULE))))
    await window.say("Go on.")
    equal(j.read("legacy.css"), OLD_STYLE, "the file")
    # Each of the ten times the chat says so once, and nothing of it is gone from the screen.
    fresh = await j.window()
    await fresh.show(window.chat)
    equal(len(fresh.all("context_compacted")), 10, "how often the chat says that it was shortened")
    mine = [m["content"] for m in fresh.all("user_turn")]
    equal(
        mine[1:], [*(f"Wish {n}." for n in range(1, 11)), "Go on."], "the messages in a new window"
    )


@job("What the person didn't say is no rule. They take one back, in words or in the Plan pane.")
async def said_and_taken_back(j: Job) -> None:
    window = await j.open_chat()
    j.model.will(
        call("task_list", rules=[RULE, "always ask before each step"]),
        say("I will.", asked=("Not kept", "always ask before each step")),
    )
    await window.say(f"A page for the club, please. {RULE.capitalize()}. Answer in Spanish.")
    equal(rules_of(window), [RULE.capitalize()], "what the Plan pane shows")
    j.model.will(
        call("task_list", rules=["answer in spanish"]), say("De acuerdo.", asked="Kept as rules")
    )
    await window.say("You forgot the Spanish.")
    equal(rules_of(window), [RULE.capitalize(), "Answer in Spanish"], "what the Plan pane shows")
    # In the Plan pane, on the computer and on the phone.
    phone = await j.phone(window)
    await phone.show(window.chat)
    new = "never touch legacy.css, but for the colours"
    mine = {"session_id": window.chat, "text": RULE.capitalize()}
    await phone.ask("edit_rule", "task_list", **mine, new_text=new)
    gone = {"session_id": window.chat, "text": "Answer in Spanish"}
    await window.ask("remove_rule", "task_list", lambda m: m["rules"] == [new], **gone)
    j.model.will(
        say("Good.", asked=(keeps(new), lambda r: "- Answer in Spanish" not in last_words(r))),
        call("task_list", asked="You may touch it now.", lifted=[{"rule": new, "said": "Good"}]),
        call(
            "task_list",
            asked=("Still a rule", new),
            lifted=[{"rule": new, "said": "you may touch it"}],
        ),
        say("Then I change it.", asked=lambda r: not keeps(new)(r)),
    )
    await window.say("And now?")
    await window.say("You may touch it now.")
    equal(window.all("task_list")[-1].get("rules"), None, "what the Plan pane shows")


@job(
    "After a summary the agent still has every wish word for word, and all forty messages can "
    "be read, in a new window and on the phone."
)
async def forty_messages(j: Job) -> None:
    j.model.when(for_a_summary, say(SUMMARY), always=True)
    window = await j.open_chat()
    said = []
    for n in range(20):
        said += [("user", f"Question {n}?"), ("assistant", f"Answer {n}.")]
        j.model.will(say(f"Answer {n}."))
        await window.say(f"Question {n}?")
    await window.ask("compact_context", "context_compacted", session_id=window.chat)
    await j.engine.end()
    await j.start()
    await window.come_back()
    phone = await j.phone(window)
    fresh = await j.window()
    for late, name in ((fresh, "a new window"), (phone, "the phone")):
        await late.show(window.chat)
        shown = [
            pair
            for mine, answer in zip(late.all("user_turn"), late.turns(), strict=True)
            for pair in (("user", mine["content"]), ("assistant", answer[1]))
        ]
        equal(shown, said, f"the messages on {name}")
        (line,) = late.all("context_compacted")
        true(
            line["seq"] > late.all("user_turn")[-1]["seq"],
            "the line stands before the last message",
        )
    j.model.will(say("All twenty."))
    await window.say("Which ones did I ask?")
    sent = j.model.calls[-1].text
    equal([n for n in range(20) if f"Question {n}?" not in sent], [], "what the agent lacks")


@job(
    "A chat too long for one look comes in parts, and a message that was cut comes whole.",
    long=True,
)
async def older_parts(j: Job) -> None:
    j.model.models[0]["context_length"] = 4_000_000
    window = await j.open_chat()
    long = 21_000
    mine = [f"Question {n}. ".ljust(long, "q") + f" So much for {n}." for n in range(40)]
    theirs = [f"Answer {n}. ".ljust(long, "a") for n in range(40)]
    for question, answer in zip(mine, theirs, strict=True):
        j.model.will(say(answer))
        await window.say(question)
    # More than the 10,000 messages a chat keeps as shipped: the forty are out of its log.
    j.model.will(say(*(f"{n} " for n in range(11_000))))
    await window.say("Count very far.")
    fresh = await j.window()
    await fresh.show(window.chat)
    (past,) = fresh.all("conversation_history")
    true(past["truncated"], "the chat was too short for this job")
    rows, older = list(past["messages"]), past["older"]
    while older is not None:
        part = await fresh.ask("load_history", "history_part", session_id=window.chat, part=older)
        rows, older = [*part["messages"], *rows], part["older"]
    starts = [f"{who} {n}." for n in range(40) for who in ("Question", "Answer")]
    equal([row["text"].split(". ")[0] + "." for row in rows[:80]], starts, "the messages, in order")
    whole = []
    for row in rows[:4]:
        part = await fresh.ask(
            "load_history", "history_part", session_id=window.chat, part=row["whole"]
        )
        whole.append(part["messages"][0]["text"])
    equal(whole, [mine[0], theirs[0], mine[1], theirs[1]], "the first messages, whole")
