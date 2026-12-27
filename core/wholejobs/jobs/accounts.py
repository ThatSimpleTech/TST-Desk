"""An account with no money left, with and without a second model to fall back on."""

from wholejobs import KEY, Job, call, equal, holds, job, refuse, say

EMPTY = "Balance too low for this request. Top up to continue."


@job("With an account that is empty the backup model takes over, and the chat says which.")
async def backup_takes_over(j: Job) -> None:
    j.put("in.csv", "day,visitors\nmon,50\n")
    j.model.will(
        call("fs_read", path="in.csv"),
        refuse(402, EMPTY),
        say("I am the first one again.", asked="And now?"),
    )
    backup = await j.another_model()
    backup.models[0]["id"] = "spare-1"
    backup.will(say("On Monday there were 50.", asked="mon,50"))
    window = await j.window()
    await window.add_model(KEY)
    # A backup is a row a person writes in the settings editor.
    shown = await window.ask("get_config_editor", "config_editor")
    row = {"slug": "spare-1", "base_url": backup.url, "context_window": 200_000}
    row |= {"max_output_tokens": 8192, "input_price": 0, "output_price": 0, "cache_read_price": 0}
    path = ["presets", "stand-in", "brain", "fallbacks", 0]
    await window.ask(
        "set_config_value", "config_editor", path=path, value=row, version=shown["version"]
    )
    await window.open_project()
    await window.show(window.chat)
    end = await window.say("How many visitors came on Monday?")
    equal(end["failed"], False, "whether the turn failed")
    equal(window.answer(), "On Monday there were 50.", "the answer")
    (moved,) = window.all("model_fallback")
    told = (moved["from_model"], moved["to_model"], moved["reason"])
    equal(told, ("stand-in-1", "spare-1", "insufficient_credits"), "what the chat says")
    await window.say("And now?")
    equal(window.answer(), "I am the first one again.", "the answer to the next message")


@job("Without a backup an empty account is named, and once it is filled the work goes on.")
async def empty_account_is_named(j: Job) -> None:
    j.put("in.csv", "day,visitors\nmon,50\n")
    j.model.will(
        call("fs_read", path="in.csv"),
        refuse(402, EMPTY),
        say("On Monday there were 50.", asked="continue"),
    )
    window = await j.open_chat()
    end = await window.say("How many visitors came on Monday?")
    equal((end["failed"], end["error_code"]), (True, "insufficient_credits"), "how the turn ended")
    equal(end["failure"]["detail"], EMPTY, "what the person reads")
    end = await window.say("I topped it up, continue")
    equal(end["failed"], False, "whether the next turn failed")
    equal(window.answer(), "On Monday there were 50.", "the answer")
    holds(j.model.calls[-1].text, "mon,50", "what the model still knows of the file")
