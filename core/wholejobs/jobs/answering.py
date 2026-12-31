"""The ways in which a model answers: a call in pieces, thoughts, a cut answer, cached words."""

from wholejobs import Job, call, call_text, equal, job, say, think, together, true


@job("A call that the model's server sends in many small pieces is run as the one that it is.")
async def call_in_pieces(j: Job) -> None:
    j.put("in/visitors.csv", "day,visitors\nmon,50\ntue,64\n")
    whole = '{"path": "in/visitors.csv"}'
    j.model.will(
        call_text("fs_read", *whole),
        call_text("fs_read", "", whole[:9], "", whole[9:20], whole[20:], asked="mon,50"),
        say("On Tuesday there were 64.", asked="tue,64"),
    )
    window = await j.open_chat()
    end = await window.say("How many visitors came on Tuesday?")
    equal(end["failed"], False, "whether the turn failed")
    calls = [c["arguments"] for c in window.all("tool_call")]
    equal(calls, [{"path": "in/visitors.csv"}] * 2, "the calls as the window shows them")
    equal(window.answer(), "On Tuesday there were 64.", "the answer")


@job("What the model only thinks is shown as its thoughts and never stands in its answer.")
async def thoughts_are_no_answer(j: Job) -> None:
    j.put("in.csv", "day,visitors\nmon,50\n")
    j.model.will(
        together(say(think("They want "), think("Monday. ")), call("fs_read", path="in.csv")),
        say(think("Fifty it is. "), "There were ", think("Said that. "), "50.", asked="mon,50"),
        say("Yes."),
    )
    window = await j.open_chat()
    await window.say("How many visitors came on Monday?")
    equal(window.answer(), "There were 50.", "the answer")
    thoughts = "".join(m["delta"] for m in window.all("assistant_reasoning"))
    equal(thoughts, "They want Monday. Fifty it is. Said that. ", "the thoughts")
    # Nor does the model find them as words that it has said.
    await window.say("Sure?")
    said = [m.get("content") for m in j.model.calls[-1].messages if m["role"] == "assistant"]
    equal(said[-1], "There were 50.", "what the model is told it has answered")


@job("What is cut off at the model's limit is not taken as finished: the model goes on with it.")
async def cut_answer_goes_on(j: Job) -> None:
    j.put("prices.txt", "peas 3\n")
    j.model.will(
        say("Beans, peas, ", finish="length"),
        say("and carrots.", asked="cut off"),
        # Half a call is not run: the model is asked for it once more.
        together(call_text("fs_read", '{"path": "pri'), say(finish="length")),
        call("fs_read", path="prices.txt"),
        say("Three.", asked="peas 3"),
    )
    window = await j.open_chat()
    end = await window.say("What do we need?")
    equal(end["failed"], False, "whether the turn failed")
    equal(window.answer(), "Beans, peas, and carrots.", "the answer")
    cut, on = (r.body["max_tokens"] for r in j.model.calls)
    true(on > cut, f"the model has no more room than before: {cut} and then {on} tokens")
    end = await window.say("And what do the peas cost?")
    equal(end["failed"], False, "whether the second turn failed")
    equal(window.answer(), "Three.", "the second answer")
    calls = [c["arguments"] for c in window.all("tool_call")]
    equal(calls, [{"path": "prices.txt"}], "the calls that were run")


@job("What a turn costs is told to the cent, with the cached words at their own price.")
async def cached_words_have_their_price(j: Job) -> None:
    # Dollars for a token, as the lists of model servers say it.
    j.model.models[0]["pricing"] = {
        "prompt": "0.00001",
        "completion": "0.00005",
        "input_cache_read": "0.000001",
    }
    j.model.will(say("One.", usage=(10_000, 100, 8_000)), say("Two.", usage=(20_000, 100, 0)))
    window = await j.open_chat()
    end = await window.say("Count.")
    # 2,000 new words at 10 dollars a million, 8,000 cached ones at 1, 100 of the answer at 50.
    equal(round(end["cost"], 6), 0.033, "the dollars of the first turn")
    end = await window.say("Count on.")
    equal(round(end["cost"], 6), 0.205, "the dollars of the second turn, with nothing cached")
    told = window.all("cost_update")[-1]
    equal(round(told["session_cost"], 6), 0.238, "the dollars of the chat")


@job("The cost says why what was sent before was paid in full again, also after a restart.")
async def reading_again_has_a_reason(j: Job) -> None:
    j.model.models[0]["pricing"] = {
        "prompt": "0.00001",
        "completion": "0.00005",
        "input_cache_read": "0.000001",
    }
    kept, lost = (60_000, 100, 59_000), (60_000, 100, 0)
    j.model.will(
        say("One.", usage=lost),
        say("Two.", usage=kept),
        say("Three.", usage=lost),
        say("Four.", usage=kept),
    )
    window = await j.open_chat()
    await window.say("Count.")
    await window.say("Go on.")
    equal(window.all("cost_update")[-1]["full_reads"], [], "the first time nothing is read again")
    await window.say("Go on.")
    (line,) = window.all("cost_update")[-1]["full_reads"]
    equal((line["reason"], line["times"]), ("forgotten", 1), "why it was read again")
    # Nearly all of it had been sent before, at 9 dollars a million more than from the cache.
    equal(55_000 < line["tokens"] <= 60_000, True, "how much was read again")
    equal(round(line["tokens"] * 9e-6 - line["extra_cost"], 5), 0, "what it cost more")
    await j.engine.end()
    await window.closed()
    await j.start()
    await window.come_back()
    await window.say("Go on.")
    equal(window.all("cost_update")[-1]["full_reads"], [line], "the reasons after a restart")
