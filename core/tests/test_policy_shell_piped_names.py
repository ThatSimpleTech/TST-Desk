"""A rule for `rm *` and names that come by a pipe (TD-5605, W2A-7)."""

from __future__ import annotations

import pytest

from tstd.autonomy import DecisionClass
from tstd.policy import PolicyConfig, PolicyRule, resolve
from tstd.tools import Tool

SHELL = Tool(name="shell")


def effect(
    rule: str,
    line: str,
    effect: str = "never",
    decision_class: DecisionClass = DecisionClass.B,
    *,
    free: bool = False,
) -> str:
    rules = [PolicyRule.model_validate({"tool": "shell", "args": rule, "effect": effect})]
    config = PolicyConfig(rules=rules)
    return resolve(config, SHELL, {"command": line}, decision_class, skip_all=free)


@pytest.mark.parametrize(
    "line",
    [
        # The names come after the program.
        "find . -name '*.log' | xargs rm",
        "find . -name '*.log' -print0 | xargs -0 rm",
        "ls | xargs -n1 rm",
        "ls | xargs -r rm --",
        "ls | xargs -- rm",
        "ls | xargs sudo rm",
        "ls | xargs env - rm",
        "ls | xargs /bin/rm",
        "ls | sudo xargs -P 4 rm",
        "ls | busybox xargs rm",
        "xargs -a list rm",
        "xargs rm < list",
        "ls | xargs -J % rm %",  # as macOS has it
        "ls | parallel rm",
        "ls | parallel -j4 rm",
        "ls | parallel --halt now,fail=1 rm",
        "ls | parallel sudo rm",
        "parallel rm ::: a.txt b.txt",
        "parallel rm :::: list",
        "parallel -a list rm",
        "ls | xargs parallel rm :::",
        "ls | xargs -n1 bash -c 'rm $0'",
        # The other spelling of `env -i`.
        "env - rm a.txt",
        "env - PATH=/bin rm a.txt",
        "env -u HOME - rm a.txt",
        "env - sudo rm a.txt",
        "env - env - rm a.txt",
        "env - bash -c 'rm a.txt'",
        "env -P /bin rm a.txt",  # as macOS has it
        "env -a ls rm a.txt",
    ],
)
def test_a_never_and_an_ask_rule_see_it(line: str) -> None:
    assert effect("rm *", line) == effect("rm *", line, free=True) == "never"
    assert effect("rm *", line, "ask", DecisionClass.A) == "ask"


@pytest.mark.parametrize(
    ("rule", "line"),
    [
        ("git push *", "echo origin main | xargs git push"),
        ("git push *", "echo origin main | xargs git -C . push"),
        ("rm -rf *", "ls | xargs rm -rf"),
        ("rm a.txt", "parallel rm ::: b.txt a.txt"),
        ("cp a d", "parallel cp ::: a b ::: c d"),
        ("cp a.txt old", "parallel cp {} old ::: a.txt"),
        ("rm", "ls | xargs rm"),
        ("rm", "ls | parallel rm"),
    ],
)
def test_with_the_words_that_are_known(rule: str, line: str) -> None:
    assert effect(rule, line, free=True) == "never"


@pytest.mark.parametrize(
    "line",
    ["ls | xargs echo rm", "ls | xargs", "ls | parallel echo", "env - ls", "env -", "rm", "ls -"],
)
def test_what_deletes_nothing_is_no_match(line: str) -> None:
    assert effect("rm *", line, free=True) == "auto"


def test_no_auto_rule_goes_by_it() -> None:
    """What comes by the pipe is nobody's yes."""
    assert effect("rm {}", "ls | xargs rm", "auto") == "ask"
    assert effect("rm *", "env - rm a.txt", "auto") == "ask"


@pytest.mark.parametrize(
    "line",
    [
        "env -u FOO -S 'rm -rf secret'",
        "env -C . -S 'rm -rf secret'",
        "env -P /bin -S 'rm -rf secret'",
        "env -a fake -S 'rm -rf secret'",
        "env --unset FOO -S 'rm -rf secret'",
        "env --chdir . --split-string 'rm -rf secret'",
        "env --unset=FOO --split-string='rm -rf secret'",
        "env -iu FOO -S'rm -rf secret'",
        "env -uS -S 'rm -rf secret'",
        "printf secret | xargs --replace rm -rf {}",
        "printf secret | xargs --replace={} rm -rf {}",
        "printf secret | xargs --eof rm -rf",
        "printf secret | xargs --max-lines rm -rf",
    ],
)
def test_env_valued_options_before_split_string_and_xargs_optional_long_flags(line: str) -> None:
    """W3A-3: valued env options before -S and GNU xargs optional-arg flags cannot hide rm."""
    assert effect("rm *", line, free=True) == "never"
