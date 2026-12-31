"""Steps of the model that go wrong: nothing is done by half, and it is told what happened."""

from wholejobs import Job, call, ending, equal, job, todo

STEP = "Raise the price of the tulips"
CHECK = "sh check.sh"


@job("An edit that fits in two places changes nothing, and what a command complains of is told.")
async def failed_steps_are_told(j: Job) -> None:
    j.put("prices.txt", "roses 3\ntulips 3\n")
    j.put("check.sh", "grep 'tulips 4' prices.txt || { echo tulips are still 3 >&2; exit 1; }\n")
    j.model.will(
        call("fs_read", path="prices.txt"),
        todo((STEP, "in_progress"), goal="The new price"),
        call("fs_edit", path="prices.txt", old_string="3", new_string="4"),
        call("shell", command=CHECK, asked=["nothing was changed", "2 occurrences"]),
        call(
            "fs_edit",
            path="prices.txt",
            old_string="tulips 3",
            new_string="tulips 4",
            asked=["exit code: 1", "tulips are still 3"],
        ),
        call("shell", command=CHECK, asked="replaced 1 occurrence"),
        *ending(STEP, CHECK, "Tulips are 4 now."),
    )
    window = await j.open_chat()
    end = await window.say("Tulips cost 4 from today. See prices.txt.", approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    equal(j.read("prices.txt"), "roses 3\ntulips 4\n", "the prices")
    (first,) = [m for m in window.all("tool_result") if m["tool_call_id"] == "call_3_0"]
    equal(first["status"], "error", "what the person sees the first edit came to")
