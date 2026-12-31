"""TD-5520: a check has three results, and only a stated pass is a pass.

One table over every place that asks a model whether work is right: no
answer is not checked, and every way of writing a fail is a fail.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Literal

import pytest

from tstd.autonomy.dod import parse_dod_verdict
from tstd.autonomy.supervisor import parse_drift_answer
from tstd.autonomy.verify import parse_verdict as parse_review
from tstd.goal_steps import read_answer
from tstd.tools.workflow import parse_verdict as parse_workflow
from tstd.verdict import names_failing_tests

Result = Literal["passed", "failed", "not checked"]


def _review(reply: str) -> Result:
    verdict, _ = parse_review(reply)
    return {"pass": "passed", "fail": "failed", "error": "not checked"}[verdict]  # type: ignore[return-value]


def _done_check(reply: str) -> Result:
    return {True: "passed", False: "failed", None: "not checked"}[parse_dod_verdict(reply)]  # type: ignore[return-value]


def _workflow(reply: str) -> Result:
    verdict, _ = parse_workflow(reply)
    return {"confirmed": "passed", "wrong": "failed"}.get(verdict, "not checked")  # type: ignore[return-value]


def _goal_item(reply: str) -> Result:
    answer = read_answer(reply, "item")
    if answer is None:
        return "not checked"
    return {"closer": "passed", "not_closer": "failed", "not_sure": "not checked"}[answer[0]]  # type: ignore[return-value]


def _drift(reply: str) -> Result:
    result = parse_drift_answer(reply)
    if result.unparseable:
        assert not result.drift_detected
        return "not checked"
    return "failed" if result.drift_detected else "passed"


#: Each checker with its own words for a pass and a fail.
CHECKERS: dict[str, tuple[Callable[[str], Result], str, str]] = {
    "review": (_review, "pass", "fail"),
    "done-check": (_done_check, "green", "red"),
    "workflow": (_workflow, "confirmed", "wrong"),
}

NO_ANSWER = [
    "",
    "   \n\n ",
    "I could not open the files.",
    "Hello from mock provider",
    "Let me look at the diff first.",
    "The service is unavailable, please try again.",
]


@pytest.mark.parametrize("reply", NO_ANSWER)
@pytest.mark.parametrize("read", [_review, _done_check, _workflow, _goal_item, _drift])
def test_no_answer_is_not_checked(read: Callable[[str], Result], reply: str) -> None:
    assert read(reply) == "not checked"


FAILS = [
    "verdict: {bad}",
    "Verdict: {BAD}",
    "**Verdict: {bad}**",
    "**Verdict:** {bad}",
    "**VERDICT**: `{bad}`",
    "verdict - {bad}",
    "verdict = {bad}",
    "The verdict is {bad}.",
    "My verdict is: {bad}",
    '{{"verdict": "{bad}", "why": "the tests break"}}',
    "Result: {bad}",
    "{BAD}",
    "**{BAD}**",
    "  {bad}.  ",
    "{BAD}: the tests break",
    "{BAD} because the tests break",
    "{BAD} - the tests break",
    "The parser drops the last row.\n\nverdict: {bad}",
    "The parser drops the last row.\n{BAD}",
    # Both, given in the same way: the fail wins wherever it is.
    "verdict: {good}\nOn a second look the last row is lost.\nverdict: {bad}",
    "verdict: {bad}\nThe header would be verdict: {good} on its own.",
    "{good}: header\n{bad}: footer",
    "- Header: {good}\n- Footer: {BAD}",
    # A pass that is denied.
    "verdict: not {good}",
    "Verdict: not a {good}",
    '{{"{good}": false}}',
    '{{"{good}": false, "why": "the tests break"}}',
    # A sign, an article or no colon before the word.
    "Verdict: \u274c {BAD}",
    "**Verdict:** \u274c {Bad}",
    "## Verdict\n\n\u274c {BAD} - tests break",
    "Verdict: \u274c",
    "Verdict {BAD}",
    "Verdict \u2192 {BAD}",
    "Verdict -> {BAD}",
    "Verdict: a {bad}",
    "My verdict would be {BAD}",
    # A sentence that is the verdict.
    "This is {bad}.",
    "The change is {bad}.",
    "Verdict: this is {bad}.",
    "I read the diff. It is {bad}.",
    "I read the diff. {BAD}.",
    "It is not {good}.",
]


@pytest.mark.parametrize("name", list(CHECKERS))
@pytest.mark.parametrize("written", FAILS)
def test_every_way_of_writing_fail_is_a_fail(name: str, written: str) -> None:
    read, good, bad = CHECKERS[name]
    reply = written.format(good=good, bad=bad, BAD=bad.upper(), Bad=bad.capitalize())
    assert read(reply) == "failed", reply


@pytest.mark.parametrize(
    "reply",
    [
        "Status: passed 3, failed 2",
        "Result: passed 10 tests, 2 failed",
        "Verdict: passed 3, failed 2",
        '{"passed": false}',
        "Verdict: failing",
        "Verdict: failure",
        "Verdict: rejected",
        "Verdict: not passing",
        "Failure: no tests",
        "This fails.",
        "The change fails the review.",
        "The change does not pass.",
        "This change doesn't pass.",
        "It's a fail.",
        "Verdict: The change fails",
        "I would fail this.",
        "I'd fail this change.",
    ],
)
def test_a_fail_in_plain_words_is_a_fail(reply: str) -> None:
    assert _review(reply) == "failed"


PASSES = [
    "verdict: {good}",
    "**Verdict: {good}**\nThe diff matches the tests.",
    '{{"verdict": "{good}"}}',
    "The diff matches the tests.\nVerdict: {good}",
    "{GOOD}",
    "{GOOD}: nothing to fix.",
    # The bad word in the reasons is not a verdict.
    "verdict: {good}\nThe old {bad} path is gone.",
    "verdict: {good}\nWithout the guard it is {bad}. With it, it is not.",
    "verdict: {good}\nBefore the change: {bad}. After it: {good}.",
    # Nothing under the bad word.
    "{bad}: 0\nverdict: {good}",
    "verdict: {good}\n\n**{Bad}:**\n- none",
    "Verdict: \u2705 {GOOD}",
    '{{"{good}": true, "{bad}": false}}',
    # What follows the answer is about the work, also when it counts nothing.
    "verdict: {good}\n0 issues found.",
    "verdict: {good} (0 issues)",
    "verdict: {good} - 0 problems",
    "**verdict: {good}**\n\n0 of 12 tests fail",
    "verdict: {good}\n\nNone.",
    "Verdict: {GOOD}\n\n**0 findings**",
    "{GOOD}\n0 failures.",
    "{GOOD} - 0 errors",
    "{GOOD} (0 failed)",
    # Or when it has the bad word in it.
    "{GOOD}\nIt is {bad}.",
    "{GOOD}. It is {bad}.",
    "{GOOD}\nButton colour: {bad}",
    'verdict: {good}\nOn error it sets status: "{bad}", as asked.',
    "verdict: {good}\nWhen the upload breaks the result is {bad}.",
    "verdict: {good}\nIt sets {good} = False, then retries.",
    "verdict: {good}\n{Bad}: nothing",
    "Status: {GOOD}\n- Old code: {BAD}\n- New code: {GOOD}",
    # An answer in the form that was asked for beats one in another form.
    "Result: {bad}\nVerdict: {good}",
    "{bad}: the footer\n\nverdict: {good}",
]


@pytest.mark.parametrize("name", list(CHECKERS))
@pytest.mark.parametrize("written", PASSES)
def test_a_stated_pass_is_a_pass(name: str, written: str) -> None:
    read, good, bad = CHECKERS[name]
    marks = {"GOOD": good.upper(), "BAD": bad.upper(), "Bad": bad.capitalize()}
    reply = written.format(good=good, bad=bad, **marks)
    assert read(reply) == "passed", reply


@pytest.mark.parametrize(
    "reply",
    [
        "Verdict: pass, but 2 tests fail",
        "Overall: pass\nTests: FAILED",
        "verdict: pass\nThe tests are still failing on Windows.",
        "verdict: pass\n2 of 12 tests fail.",
        "Verdict: pass. There are 3 failing unit tests.",
        "PASS\n10 passed, 2 failed in 3.1s",
        "PASS\n**Tests:** \u274c failing",
        # TD-5605
        "Verdict: pass. There is a failing test.",
        "Verdict: pass. 2 of 9 tests do not pass.",
        "PASS. pytest reports 1 failure.",
        "PASS. Tests were run and 2 failed.",
        "PASS. I ran the tests: 2 failed.",
        "PASS. If you run npm test, 2 tests fail.",
        "PASS. npm test exits with code 1.",
        "PASS. test_cart fails.",
        "PASS\nFAILED tests/test_cart.py::test_total",
        "PASS\n==== 2 failed, 9 passed in 3.10s ====",
        "PASS. The tests are red.",
        "PASS. The suite is still red.",
        "PASS. Not all tests pass.",
        "PASS. The tests in test_cart.py fail.",
        "PASS. Two of the new tests fail.",
        "PASS. The code is right, but the tests still fail.",
        "PASS. The change is fine (2 tests still fail on Windows).",
        "PASS. The header is right and the tests fail.",
        "PASS. The tests fail, not because of this change.",
        "PASS. 2 tests fail. All the others pass now.",
        "PASS\n- Tests: 2 failed",
        "PASS, 3 failing tests remain.",
    ],
)
def test_a_pass_that_names_failing_tests_is_not_checked(reply: str) -> None:
    """The two do not go together, so nobody knows which was meant (TD-5549)."""
    assert _review(reply) == "not checked"


@pytest.mark.parametrize(
    "reply",
    [
        "verdict: pass\n0 of 12 tests fail",
        "Verdict: pass\n0 tests failed",
        "PASS: no failing tests",
        "verdict: pass\nWithout the guard 2 tests fail.",
        "verdict: pass\n2 tests failed before the change. All pass now.",
        "verdict: pass\nTests: failed 0, passed 12",
        "verdict: pass\nThe new tests don't fail when the net is down.",
        "verdict: pass\nIt adds a test that fails without the fix.",
        "PASS\n12 passed, 0 failed",
        "verdict: pass\nA failed upload is tried again, and the tests cover it.",
        # TD-5605: what the work does with tests that fail, and what failed before it.
        "PASS. The change fixes the two failing tests.",
        "Verdict: pass. All three failing tests now pass.",
        "PASS - the 2 failing tests pass now.",
        "Verdict: pass. The new test fails on the old code and passes with the change.",
        "PASS. Both tests fail on the base branch and pass here.",
        "PASS: handles test failures correctly.",
        "PASS\nTest failures are reported to the user as asked.",
        'PASS. The runner now prints "2 failed, 3 passed" in red as requested.',
        "PASS. The summary line shows 2 failed, 3 passed for the sample.",
        "PASS. Added tests: failure path, empty input.",
        "PASS. Test: failing login shows the message.",
        "PASS. The one failing test is in an unrelated file and failed on main too.",
        "PASS. Tests fail to run in the sandbox because npm is missing, but the code is right.",
        "PASS. The tests: failure and success cases are both covered.",
        "PASS. Fixes the test failures in test_cart.py.",
        "PASS. The page lists all failed tests in red.",
        "PASS. A test failure is now shown in the panel.",
        "PASS. The dashboard shows how many tests failed.",
        "PASS. The 3 failed tests are retried as asked.",
        "PASS. Tests failing logins and empty input.",
        "PASS. Both failing tests are fixed.",
        "PASS. The tests failed at first. All pass now.",
        "PASS. When the net is down, 2 tests fail, which is what was asked.",
        "PASS. The tests do not pass a token, which is right.",
        "PASS\nTests failed: 0",
    ],
)
def test_a_pass_that_says_no_test_fails_stays_a_pass(reply: str) -> None:
    assert _review(reply) == "passed"


@pytest.mark.parametrize("word", ["test_", "a, test_", "and ", "2 of ", "tests in ", "1,", "= "])
def test_a_long_answer_is_read_at_once(word: str) -> None:
    began = time.monotonic()
    assert not names_failing_tests(word * 20_000)
    assert time.monotonic() - began < 5


_TABLE = "| Claim | Finding |\n|---|---|\n| 1. adds a total | in the diff |"


@pytest.mark.parametrize(
    "after",
    [
        f"\n{_TABLE}",
        f"\n\n{_TABLE}",
        "\n/src/cart.js returns 0 for an empty list.",
        "\n\n// api/cart.js is right",
        "\n\nOr rather: the header is there and the test covers it.",
    ],
    ids=["table", "blank-line-and-table", "path", "comment", "or"],
)
def test_what_starts_the_next_line_is_no_unfilled_choice(after: str) -> None:
    """A "|" on the verdict's own line is one ("pass | fail"), a table under it is not."""
    assert _review(f"verdict: pass{after}") == "passed"
    assert _review(f"verdict: fail{after}") == "failed"
    for word in ("confirmed", "doubtful", "wrong"):
        verdict, reasons = parse_workflow(f"VERDICT: {word}{after}")
        assert verdict == word
        assert reasons.splitlines()[0] == after.strip().splitlines()[0]
    assert _done_check(f"GREEN{after}") == "passed"


@pytest.mark.parametrize(
    "beside",
    [
        "\n\nBefore the change the run ended with\n```\n{BAD}\n```\nNow it is clean.",
        "\n\nThe old run said:\n> {BAD}",
        "\nStates covered:\n- pending\n- {bad}\n- done",
        "\nStates covered:\n* {bad}\n* done",
    ],
    ids=["code", "quote", "list", "star-list"],
)
@pytest.mark.parametrize("name", list(CHECKERS))
def test_only_the_asked_for_form_counts_beside_the_answer(name: str, beside: str) -> None:
    """A lone "FAILED" in a quote or a list is about the work (TD-5520)."""
    read, good, bad = CHECKERS[name]
    asked = good.upper() if name == "done-check" else f"verdict: {good}"
    assert read(asked + beside.format(bad=bad, BAD=bad.upper())) == "passed"


def test_a_word_beside_the_answer_counts_where_a_word_was_asked_for() -> None:
    """A reviewer was asked for "verdict: ...", the goal's judge for one word."""
    assert _review("verdict: pass\n\n**FAIL**") == "passed"
    assert _workflow("VERDICT: confirmed\n\n**WRONG**") == "passed"
    assert _done_check("GREEN\n\n**RED**") == _done_check("GREEN\nRED") == "failed"
    assert _done_check("verdict: green\nRED") == "failed"
    assert _done_check("GREEN\nStatus: red dot shown when offline") == "passed"
    # With no answer beside it, a quoted or listed word is all there is.
    assert _done_check("```\nRED\n```") == _done_check("- RED") == _done_check("> RED") == "failed"
    assert _done_check("```\nGREEN\n```") == "passed"


@pytest.mark.parametrize("why", ["\n0 of 3 tests pass", "\n\nNone.", " (0 of 3)", " - 0 of 3"])
@pytest.mark.parametrize("name", list(CHECKERS))
def test_a_stated_fail_is_a_fail_whatever_it_counts(name: str, why: str) -> None:
    read, _, bad = CHECKERS[name]
    assert read(f"verdict: {bad}{why}") == read(f"{bad.upper()}{why}") == "failed"


def test_a_tally_without_a_fail_is_a_pass() -> None:
    assert _review("Status: passed 3, failed 0") == "passed"
    assert _review("Result: passed 10 tests, 0 failed") == "passed"


UNSTATED = [
    # An unfilled choice from the instructions.
    "verdict: {good} | {bad}",
    "verdict: {good}/{bad}",
    "verdict: {good} or {bad}",
    # The word in a sentence that says something else.
    "{Good} is what I would say if the tests had run",
    "I would not call this {good} or {bad} yet.",
    "This is {bad} on the old code, so I looked at the new one.",
    "verdict: not {bad}",
    '{{"{bad}": false}}',
]


@pytest.mark.parametrize("name", list(CHECKERS))
@pytest.mark.parametrize("written", UNSTATED)
def test_a_word_in_passing_is_no_verdict(name: str, written: str) -> None:
    read, good, bad = CHECKERS[name]
    reply = written.format(good=good, bad=bad, Good=good.capitalize())
    assert read(reply) == "not checked", reply


@pytest.mark.parametrize("bit", ["\u2192 ", ": **", ". ", "> ", "verdict ", "passed 1 ", "\n"])
def test_a_reply_that_repeats_itself_is_read_at_once(bit: str) -> None:
    started = time.perf_counter()
    _review(bit * 20_000)
    assert time.perf_counter() - started < 2


def test_passing_this_would_be_a_mistake_is_not_a_pass() -> None:
    assert _review("Passing this would be a mistake.") != "passed"
    assert _review("Verdict: pass would be wrong here, so verdict: fail") == "failed"


@pytest.mark.parametrize(
    "reply",
    [
        "Fail, the footer is missing",
        "**Failed:** no footer",
        "Falls short, no footer",
        "No, bare",
        "Fail because the tests break",
        "Fails to load on a phone",
        "Falls short because the footer is missing",
        "\u274c No, broken",
        "It fails",
        "Failing: no footer",
        "Failure: no footer",
    ],
)
def test_a_goal_item_that_fails_is_reopened(reply: str) -> None:
    assert _goal_item(reply) == "failed"


@pytest.mark.parametrize(
    ("reply", "result"),
    [
        ("YES\nNO\nYES", "passed"),
        ("1. YES, it serves it\n2. NO DRIFT\n3. YES: the tests pass", "passed"),
        ("1. NO, the work left the objective\n2. DRIFT\n3. YES", "failed"),
        ("**1.** YES\n**2.** DRIFTED\n**3.** YES", "failed"),
        ("1. Does it serve the objective? YES\n2. Has it drifted? NO\n3. Progress? YES", "passed"),
        ("1. Does it serve the objective? YES\n2. Has it drifted? NO\n3. Progress? NO", "failed"),
        # One clear answer that says drift is enough.
        ("1. NO, it left the objective\n2. hard to say\n3. YES", "failed"),
        ("1. YES\n2. hard to say\n3. YES", "not checked"),
        # Two of the three: nobody judged the third.
        ("YES\nNO", "not checked"),
        # A sentence that starts with the word is not the word.
        ("No problem, it serves the objective\nNo issues\nYes", "not checked"),
        # The same question answered both ways.
        ("1. YES\n2. NO\n3. YES\n1. NO", "not checked"),
    ],
)
def test_the_drift_check_reads_its_three_answers(reply: str, result: Result) -> None:
    assert _drift(reply) == result


@pytest.mark.parametrize("read", [_review, _workflow, _goal_item])
def test_what_the_checker_could_not_do_is_no_verdict(read: Callable[[str], Result]) -> None:
    assert read("Failed to find a problem.") == "not checked"
    assert read("Failed to open the files, so I looked at the diff.") == "not checked"
    assert read("Failed: the tests break") == "failed"


def test_a_workflow_check_reads_every_form_of_fail() -> None:
    for word in ("wrong", "fail", "fails", "failed"):
        assert parse_workflow(f"VERDICT: {word}\nthe last row is lost")[0] == "wrong"


def test_a_workflow_check_keeps_the_reviewers_own_doubt() -> None:
    assert parse_workflow("VERDICT: doubtful\nno source")[0] == "doubtful"
    assert parse_workflow("VERDICT: confirmed\nVERDICT: doubtful")[0] == "doubtful"
    assert parse_workflow("Doubtful: no source")[0] == "doubtful"
