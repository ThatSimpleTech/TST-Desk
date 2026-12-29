"""A model that takes in little at once, as one on the person's own computer often does."""

from wholejobs import Job, call, ending, equal, holds, job, lacks, say, todo, true

WINDOW = 16_000
STEP = "Round every price up"
CHECK = "sh check.sh"
START = {
    *("fs_read", "fs_list", "fs_grep", "fs_write", "fs_edit"),
    *("shell", "task_list", "ask_user", "tool_search"),
}


def shop(j: Job) -> None:
    """A project of 612 files; the prices stand in one of them, with 120 lines."""
    for area in ("orders", "stock", "users"):
        for part in range(6):
            for number in range(34):
                j.put(f"src/{area}/part_{part}/{area}_{number:02d}.py", f"# {area} {number}\n")
    lines = [f"PRICE_{number:03d} = {number}.5  # euros" for number in range(120)]
    j.put("src/prices.py", "\n".join([*lines, "", "def shown(price):", "    return price", ""]))
    j.put("check.sh", "grep -q 'return math.ceil(price)' src/prices.py\n")


@job("A model of 16,000 tokens reads, edits, checks and ends its work, and forgets nothing.")
async def small_model_does_a_small_job(j: Job) -> None:
    shop(j)
    j.model.models[0]["context_length"] = WINDOW
    j.model.will(
        call("fs_list", path="src", pattern="*.py", asked="See src/prices.py"),
        call("fs_read", path="src/prices.py", asked="prices.py"),
        todo((STEP, "in_progress"), goal="Prices are shown rounded up", asked="119.5  # euros"),
        call(
            "fs_edit",
            path="src/prices.py",
            old_string="    return price",
            new_string="    return math.ceil(price)",
        ),
        call(
            "fs_edit",
            path="src/prices.py",
            old_string="PRICE_000 =",
            new_string="import math\n\nPRICE_000 =",
        ),
        call("shell", command=CHECK, asked="replaced 1 occurrence"),
        *ending(STEP, CHECK, "Prices are shown rounded up now."),
    )
    window = await j.open_chat()
    end = await window.say("Show every price rounded up. See src/prices.py.", approving=True)
    equal(end["outcome"], "checked", "how the turn ended")
    holds(j.read("src/prices.py"), "return math.ceil(price)", "the file")
    equal(window.all("context_compacted"), [], "whether the chat had to be shortened")

    first, *_, last = j.model.calls
    equal(set(first.tools), START, "the tools it starts with")
    # The project is told by its folders; the files are a call away.
    holds(first.system, "src/orders/part_0/ 34", "what the model is told of the project")
    lacks(first.system, "orders_01.py", "what the model is told of the project")
    # What it read at the start is still there at the end.
    holds(last.text, "PRICE_119 = 119.5", "what the last request holds")
    sizes = [len(request.raw) // 4 for request in j.model.calls]
    j.tell(f"the first request had some {sizes[0]} tokens, the largest {max(sizes)}")
    true(sizes[0] < WINDOW * 0.35, f"the first request has some {sizes[0]} tokens")


@job("A small model finds a tool it doesn't start with by what the tool is for, and keeps it.")
async def small_model_finds_a_tool(j: Job) -> None:
    j.put("report.txt", "50 on Monday\n")
    j.model.models[0]["context_length"] = WINDOW
    j.model.will(
        call("tool_search", query="give the user a file"),
        call("send_file", files=["report.txt"], asked="send_file: Send files to the user"),
        say("Here it is."),
        say("You're welcome."),
    )
    window = await j.open_chat()
    await window.say("Send me the report.")
    await window.say("Thanks.")
    listed = await window.ask("list_artifacts", "artifact_list", session_id=window.chat)
    equal([file["name"] for file in listed["artifacts"]], ["report.txt"], "the files sent")
    first, *others = [request.body["tools"] for request in j.model.calls]
    names = [tool["function"]["name"] for tool in first]
    lacks(str(names), "send_file", "the tools it starts with")
    for tools in others:
        equal(tools[: len(first)] == first, True, "whether the tools before it are the same")
        holds(str([tool["function"]["name"] for tool in tools]), "send_file", "its tools later")
