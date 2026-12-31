"""A chat that grows larger than what the model can take."""

from wholejobs import Job, Request, equal, holds, job, say, true

SUMMARY = """## Goal
A party for ten.
## Decisions
The cake is lemon.
## Files touched
none
## Open items
none"""


def for_a_summary(request: Request) -> bool:
    """Whether the engine asks for a summary of the chat."""
    return "You write the summary" in request.text


@job("A chat that gets too long is shortened: the model keeps what counts, the person everything.")
async def long_chat_is_shortened(j: Job) -> None:
    j.model.models[0]["context_length"] = 24_000
    # It is asked for one again before the last answer: the person's words stay in it.
    j.model.when(for_a_summary, say(SUMMARY, asked="The cake shall be lemon."), always=True)
    j.model.will(*(say(f"Answer {n}.") for n in range(1, 5)), say("Lemon.", asked="Which cake?"))
    window = await j.open_chat()
    wishes = ["The cake shall be lemon.", "Ten guests.", "On Sunday.", "Outside."]

    async def tell(n: int) -> int:
        """One of the wishes, long, as with a list pasted into it; where its turn ended."""
        end = await window.say(f"{wishes[n - 1]} " + f"guest{n} " * 1500)
        equal(end["failed"], False, f"whether turn {n} failed")
        return int(end["seq"])

    for n in (1, 2, 3):
        over = await tell(n)
    # The chat is three quarters full: its summary is written now, while nobody writes. What it
    # cost is told when it is there, after the cost of the turn itself.
    await window.wait("cost_update", fits=lambda m: m["seq"] > over)
    await tell(4)
    (shorter,) = window.all("context_compacted")
    equal((shorter["trigger"], shorter["fallback"]), ("auto", None), "how it was shortened")
    await window.say("Which cake?")
    equal(window.answer(), "Lemon.", "the answer")
    last = j.model.calls[-1].text
    holds(last, "The cake is lemon.", "what the model still knows")
    # Their own words too (TD-5597), with the middle of the long list left out.
    holds(last, "The cake shall be lemon. guest1", "what the model is sent")
    true(last.count("guest1") < 750, f"{last.count('guest1')} of 1500 words of a list are sent")
    fresh = await j.window()
    await fresh.show(window.chat)
    first = fresh.all("user_turn")[0]["content"]
    equal(first, f"{wishes[0]} " + "guest1 " * 1500, "the first message in a new window")
    equal(len(fresh.all("user_turn")), 5, "how many messages the person still sees")
