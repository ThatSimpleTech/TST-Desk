"""A turn that waits, for the person or for a command, while a server remembers for minutes only."""

from wholejobs import Job, Request, call, equal, job, say

#: Runs until there is a file called go; looks for it ten times a second.
SLOW = "while [ ! -e go ]; do sleep 0.1; done; echo finished"


def _one_word(request: Request) -> bool:
    return request.body.get("max_tokens") == 1


@job("While a turn waits, the last request goes out again for one word, so it isn't forgotten.")
async def a_long_wait_keeps_the_memory(j: Job) -> None:
    j.model.models[0]["pricing"] = {
        "prompt": "0.000001",
        "completion": "0.000004",
        "input_cache_read": "0.00000002",
    }
    j.model.when(_one_word, say("The", usage=(50_000, 1, 50_000)), always=True)
    j.model.will(
        call("shell", command=SLOW),
        say("It is done.", asked="finished", usage=(50_000, 100, 49_000)),
    )
    window = await j.open_chat()
    # As a person may do for a server of their own, whose memory they know: one more line.
    shown = await window.ask("get_config_editor", "config_editor")
    after = len(shown["values"]["keep_prompt_warm"])
    rule = {"host": "127.0.0.1", "models": ["stand-in-*"], "seconds": 5}
    await window.ask(
        "set_config_value",
        "config_editor",
        path=["keep_prompt_warm", after],
        value=rule,
        version=shown["version"],
    )
    # A chat keeps the settings it was opened with.
    await window.open_project()
    await window.show(window.chat)
    await window.write("Run the slow thing.")
    await j.model.asked(2)  # the first small call: the person hasn't said yes yet
    await window.approve()
    await j.model.asked(3)  # and one while the command runs
    j.put("go", "")
    end = await window.end()
    equal(window.answer(), "It is done.", "the answer")

    first, *others = j.model.calls
    small = [request for request in others if _one_word(request)]
    equal(len(small), 2, "how many small calls went out")
    for request in small:
        for part in ("model", "messages", "tools"):
            equal(request.body[part] == first.body[part], True, f"whether its {part} are the same")
        equal(request.body.get("stream", False), False, "whether it asks for a stream")
    # A thousandth of a dollar each for 50,000 remembered words, and the one of the answer.
    told = window.all("cost_update")[-1]
    spent = told["session_cost"] - end["cost"]
    equal(round(spent - len(small) * 0.001004, 6), 0, "what the small calls cost")
    said = [m["delta"] for m in window.all("assistant_delta")]
    equal("The" in said, False, "whether the chat shows anything of their answers")
