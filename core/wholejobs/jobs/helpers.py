"""A model that hands a part of the work to a helper."""

from wholejobs import (
    Job,
    Request,
    call,
    ending,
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
#: Runs until there is a file called go; looks for it ten times a second.
SLOW = "while [ ! -e go ]; do sleep 0.1; done; echo finished"


def to_the_helper(request: Request) -> bool:
    """Whether the request is one of the read-only research helper's."""
    return "You are a read-only research worker" in request.text


def to_coding_helper(request: Request) -> bool:
    """Whether the request is one of the writing helper's."""
    return "You are a one-level worker." in request.text


def _one_word(request: Request) -> bool:
    return request.body.get("max_tokens") == 1


@job("A helper gets its task and no more, may only read, and what it found is in the answer.")
async def helper_does_a_part(j: Job) -> None:
    j.put("long.txt", "one\ntwo\nthree\n")
    j.model.when(
        to_the_helper,
        call("fs_read", path="long.txt"),
        say("It has 3 lines."),
        # TD-5604: a research helper gets one comparison with its request and no todo list.
        say("Goal: met", asked="Before you end, compare"),
    )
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
    equal(helper["output"], "It has 3 lines.", "what the person sees the helper found")
    lacks(helper["output"], "Goal:", "no internal goal line leaks into the helper report")
    holds(window.answer(), "long.txt has 3 lines.", "the answer")
    theirs = [r for r in j.model.calls if to_the_helper(r)]
    equal(len(theirs), 3, "research helper makes one comparison after answering")
    for name in ("fs_write", "fs_edit", "delegate", "task_list"):
        true(name not in theirs[0].tools, f"a helper that only reads has no {name}")
    lacks(theirs[0].text, "How many lines does", "what the helper is told of the chat")
    lacks(theirs[2].text.lower(), "todo list", "research helper is never asked for a todo list")
    for step in helper.get("transcript") or []:
        lacks(step["text"], "Goal:", "no internal goal line leaks into the helper transcript")


@job(
    "A helper that changes files keeps its own list, checks its work, reports checked, "
    "and hides its review rounds from the chat."
)
async def coding_helper_checks_its_work(j: Job) -> None:
    parent_step = "Have a helper build and verify greet.py"
    check = "python3 test_greet.py"
    j.model.when(
        to_coding_helper,
        # First write before a goal comes back unrun.
        call("fs_write", path="greet.py", content="def greet():\n    return 'hi'\n"),
        todo(
            ("Write greet.py", "in_progress"),
            ("Write test_greet.py", "pending"),
            goal="Write greet.py and verify it with test_greet.py",
            asked="Not run: write the goal first",
        ),
        call("fs_write", path="greet.py", content="def greet():\n    return 'hi'\n"),
        call(
            "fs_write",
            path="test_greet.py",
            content="from greet import greet\nassert greet() == 'hi'\nprint('OK')\n",
        ),
        call("shell", command=check),
        todo(("Write greet.py", "done"), ("Write test_greet.py", "done")),
        say("Yes, test_greet.py passed.\n\nWrote greet.py and test_greet.py.", asked="You marked"),
        call("shell", command=check, asked="Review round 1"),
        say("Goal: met", asked="exit code: 0"),
    )
    j.model.will(
        todo((parent_step, "in_progress"), goal="Build greet.py via a helper"),
        call("tool_search", query="select:delegate"),
        call(
            "delegate",
            task="Write greet.py and test_greet.py and run python3 test_greet.py.",
            kind="worker",
        ),
        call("shell", command=check, asked="Outcome: checked."),
        *ending(parent_step, check, "greet.py is ready and checked."),
    )
    window = await j.open_chat()
    end = await window.say("Build greet.py using a coding helper.", approving=True)
    equal(end["outcome"], "checked", "parent turn outcome")
    (delegate_call,) = [
        m for m in window.all("tool_call") if m["name"] == "delegate" and not m.get("worker_id")
    ]
    (helper,) = [
        m for m in window.all("tool_result") if m["tool_call_id"] == delegate_call["tool_call_id"]
    ]
    holds(helper["output"], "Wrote greet.py and test_greet.py.", "helper summary kept")
    holds(helper["output"], "Outcome: checked.", "helper reports checked")
    lacks(helper["output"], "Goal:", "no Goal: line in helper summary")
    lacks(helper["output"], "Yes, test_greet.py", "no step answer in helper summary")
    # The person sees nothing of the helper's list, review rounds, or internal answers.
    for event in window.all("task_list"):
        items = [i["content"] for i in event["items"]]
        true("Write greet.py" not in items, "helper task list never enters the chat")
    true(
        not any(e.get("worker_id") for e in window.all("todo_loop")),
        "no helper todo_loop event reaches the chat",
    )
    equal(
        [e for e in window.all("todo_loop") if e["kind"] == "review_started"],
        [],
        "helper review round never fires a chat review_started event",
    )
    for step in helper.get("transcript") or []:
        if step["kind"] == "reply":
            lacks(step["text"], "Goal:", "no Goal: line in helper transcript")
            lacks(step["text"], "Yes, test_greet.py", "no step answer in helper transcript")


@job(
    "A helper whose own check still fails reports what is missing instead of checked, "
    "with its rounds hidden from the chat."
)
async def coding_helper_reports_missing_when_check_fails(j: Job) -> None:
    j.put("check.py", "import sys\nprint('FAIL: wrong total')\nsys.exit(1)\n")
    check = "python3 check.py"
    j.model.when(
        to_coding_helper,
        todo(("Fix calc.py", "in_progress"), goal="Fix calc.py so check.py passes"),
        call("fs_write", path="calc.py", content="total = 0\n"),
        call("shell", command=check),
        todo(("Fix calc.py", "blocked", "check.py still fails")),
        say("Wrote calc.py, but check.py still fails."),
        call("shell", command=check, asked="Review round 1"),
        say("Goal: needs the user, check.py still fails on calc.py", asked="exit code: 1"),
    )
    j.model.will(
        todo(("Have a helper fix calc.py", "in_progress"), goal="Fix calc.py via a helper"),
        call("tool_search", query="select:delegate"),
        call("delegate", task="Fix calc.py and pass python3 check.py.", kind="worker"),
        todo(
            ("Have a helper fix calc.py", "blocked", "check.py still fails"),
            asked="Outcome: not finished",
        ),
        say("The helper wrote calc.py, but check.py still fails."),
        call("shell", command=check, asked="Review round 1"),
        say("Goal: needs the user, check.py still fails", asked="exit code: 1"),
    )
    window = await j.open_chat()
    await window.say("Ask a helper to fix calc.py.", approving=True)
    (delegate_call,) = [
        m for m in window.all("tool_call") if m["name"] == "delegate" and not m.get("worker_id")
    ]
    (helper,) = [
        m for m in window.all("tool_result") if m["tool_call_id"] == delegate_call["tool_call_id"]
    ]
    holds(helper["output"], "Wrote calc.py, but check.py still fails.", "helper summary kept")
    holds(helper["output"], "Outcome: not finished", "helper reports not finished")
    holds(helper["output"], "check failed:", "helper names failing check")
    holds(helper["output"], "check.py", "helper names check.py")
    lacks(helper["output"], "Outcome: checked", "helper does not claim checked")
    lacks(helper["output"], "Goal:", "no Goal: line in helper summary")
    for event in window.all("task_list"):
        items = [i["content"] for i in event["items"]]
        true("Fix calc.py" not in items, "helper task list never enters the chat")


@job(
    "While a helper waits for its own slow command, its prompt is kept warm with small calls "
    "just like the parent chat's waits."
)
async def helper_wait_keeps_its_memory_warm(j: Job) -> None:
    j.model.models[0]["pricing"] = {
        "prompt": "0.000001",
        "completion": "0.000004",
        "input_cache_read": "0.00000002",
    }
    # Register _one_word first so every max_tokens=1 keep-warm call lands here.
    j.model.when(_one_word, say("The", usage=(5_000, 1, 5_000)), always=True)
    j.model.when(
        to_coding_helper,
        todo(("Run the slow command", "in_progress"), goal="Run the slow command"),
        together(
            say("Starting the slow command.", usage=(5_000, 50, 0)),
            call("shell", command=SLOW),
        ),
        todo(("Run the slow command", "done", "finished"), asked="finished"),
        say("Yes, finished.\n\nThe slow command finished.", asked="You marked"),
        call("shell", command="test -e go", asked="Review round 1"),
        say("Goal: met", asked="exit code: 0"),
    )
    j.model.will(
        todo(("Run the slow command via a helper", "in_progress"), goal="Run the slow command"),
        call("tool_search", query="select:delegate"),
        call("delegate", task="Run the slow command and report when it finishes.", kind="worker"),
        call("shell", command="test -e go", asked="Outcome: checked."),
        *ending(
            "Run the slow command via a helper",
            "test -e go",
            "The helper finished the slow command.",
        ),
    )
    window = await j.open_chat()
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
    # Reopen the chat so it picks up the new keep_prompt_warm rule.
    await window.open_project()
    await window.show(window.chat)
    await window.write("Have a helper run the slow command.")
    await window.approve()  # delegate
    await window.approve()  # helper's SLOW shell command

    def helper_keep(req: Request) -> bool:
        return _one_word(req) and to_coding_helper(req)

    # Wait until at least one keep-warm call goes out for the helper itself.
    while not any(helper_keep(r) for r in j.model.calls):
        await j.model.asked(len(j.model.calls) + 1)
    j.put("go", "")
    end = await window.end(approving=True)

    small = [r for r in j.model.calls if helper_keep(r)]
    true(len(small) >= 1, "at least one small keep-warm call went out for the helper")
    first_small = small[0]
    idx = j.model.calls.index(first_small)
    prev_helper = [r for r in j.model.calls[:idx] if to_coding_helper(r) and not _one_word(r)][-1]
    for part in ("model", "messages", "tools"):
        equal(
            first_small.body[part] == prev_helper.body[part],
            True,
            f"helper keep-warm call keeps the same {part}",
        )
    equal(first_small.body.get("stream", False), False, "keep-warm call does not stream")
    told = window.all("cost_update")[-1]
    true(told["session_cost"] > end["cost"], "off-turn keep-warm spend appears on session_cost")
    holds(window.answer(), "The helper finished the slow command.", "parent answered cleanly")
    lacks(window.answer(), "The\n", "keep-warm answer never leaks into chat")
    equal("The" in [m["delta"] for m in window.all("assistant_delta")], False, "no keep-warm delta")
