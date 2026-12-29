"""A model that hands a part of the work to a helper."""

from wholejobs import (
    Job,
    Request,
    call,
    equal,
    holds,
    job,
    lacks,
    reviewed,
    say,
    todo,
    together,
    true,
)

STEP = "Count the lines"
CHECK = "test 3 = $(wc -l < long.txt)"
ASK = "Count the lines of long.txt"


def to_the_helper(request: Request) -> bool:
    """Whether the request is one of the helper's."""
    return "You are a read-only research worker" in request.text


@job("A helper gets its task and no more, may only read, and what it found is in the answer.")
async def helper_does_a_part(j: Job) -> None:
    j.put("long.txt", "one\ntwo\nthree\n")
    j.model.when(to_the_helper, call("fs_read", path="long.txt"), say("It has 3 lines."))
    j.model.will(
        todo((STEP, "in_progress"), goal="The number of lines"),
        call("tool_search", query="select:delegate"),
        together(say("I ask a helper."), call("delegate", task=ASK, kind="research")),
        call("shell", command=CHECK, asked="It has 3 lines."),
        *reviewed(STEP, CHECK, "long.txt has 3 lines."),
    )
    window = await j.open_chat()
    end = await window.say("How many lines does long.txt have?", approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    (helper,) = [m for m in window.all("tool_result") if m["tool_call_id"] == "call_3_0"]
    holds(helper["output"], "It has 3 lines.", "what the person sees the helper found")
    holds(window.answer(), "long.txt has 3 lines.", "the answer")
    theirs = [r for r in j.model.calls if to_the_helper(r)]
    for name in ("fs_write", "fs_edit", "delegate"):
        true(name not in theirs[0].tools, f"a helper that only reads has no {name}")
    lacks(theirs[0].text, "How many lines does", "what the helper is told of the chat")
