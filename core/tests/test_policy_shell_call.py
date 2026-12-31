"""A rule for a command holds in a shell that is called with options too (TD-5608).

``bash -euo pipefail -c 'curl x'`` ran without a question although the person had said
never to ``curl``, when "skip all approvals" was on or nobody was there: the ``pipefail``
was taken for the file that bash runs, and nobody read the script behind it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tstd.autonomy import Boundary, DecisionClass, DecisionClassifier, DecisionRequest
from tstd.policy import PolicyConfig, PolicyRule, resolve_explained
from tstd.policy_shell import split_command
from tstd.policy_shell_call import shell_call
from tstd.tools import Tool

SHELL = Tool(name="shell")


def _rule(args: str, effect: str) -> PolicyRule:
    return PolicyRule.model_validate({"tool": "shell", "args": args, "effect": effect})


def _effect(command: str, *rules: PolicyRule, **how: bool) -> str:
    policy = PolicyConfig(rules=list(rules))
    return resolve_explained(policy, SHELL, {"command": command}, DecisionClass.B, **how).effect


def _effects(command: str, rule: PolicyRule) -> tuple[str, ...]:
    """Asked as usual, with "skip all approvals" on, and in a run that is left alone."""
    return (
        _effect(command, rule),
        _effect(command, rule, skip_all=True),
        _effect(command, rule, autonomy=True),
    )


@pytest.mark.parametrize(
    "command",
    [
        "bash -euo pipefail -c 'curl x'",
        "bash -eo pipefail -c 'curl x'",
        "bash -e -o pipefail -c 'curl x'",
        "bash -O extglob -c 'curl x'",
        "bash +O extglob -c 'curl x'",
        "bash -euo pipefail -O extglob -c 'curl x'",
        "bash -oO pipefail extglob -c 'curl x'",
        "bash -co pipefail 'curl x'",
        "bash -c -o pipefail -- 'curl x'",
        "bash --rcfile /dev/null -c 'curl x'",
        "bash --norc -euo pipefail -c 'curl x' name arg",
        "bash 2>&1 -euo pipefail -c 'curl x'",
        "bash -euo pipefail -c 'cd web\nif [ -f a ]; then curl x; fi'",
        "sh -eo pipefail -c 'curl x'",
        "dash -euo pipefail -c 'curl x'",
        "zsh -euo pipefail -c 'curl x'",
        "zsh -oextendedglob -c 'curl x'",
        "rbash -c 'curl x'",
        "fish -c 'curl x'",
        "$SHELL -euo pipefail -c 'curl x'",
        "\"${BASH}\" -c 'curl x'",
        "$(which bash) -euo pipefail -c 'curl x'",
        "/usr/bin/env bash -euo pipefail -c 'curl x'",
        "env -S 'bash -euo pipefail -c \"curl x\"'",
        "sudo -u bob bash -eo pipefail -c 'curl x'",
        "timeout -k 1 5 bash -euo pipefail -c 'curl x'",
        "ls | xargs -I{} bash -euo pipefail -c 'curl x'",
        "find . -exec bash -euo pipefail -c 'curl x' \\;",
        "bash -euo pipefail -c 'bash -euo pipefail -c \"curl x\"'",
        "x=$(bash -euo pipefail -c 'curl x')",
        # The script that it is fed.
        "bash -euo pipefail <<'SH'\ncurl x\nSH",
        "bash -O extglob <<SH\ncurl x\nSH",
        "bash --rcfile f <<'SH'\ncurl x\nSH",
        "timeout 5 bash -euo pipefail <<'SH'\ncurl x\nSH",
        "bash -euo pipefail -s a b <<'SH'\ncurl x\nSH",
        "bash -euo pipefail <<< 'curl x'",
        "bash -euo pipefail - <<< 'curl x'",
        "bash /dev/stdin a <<'SH'\ncurl x\nSH",
        # Where the line can't be cut with confidence, the script is still read whole.
        "[[ -f a ]] && bash -c 'curl x'",
        'n=$((1 + 2)); bash -euo pipefail -c "curl x"',
        "bash -c $'curl x'",
        "bash -c $'set -e\\ncurl x'",
        "bash -c $'\\x63url x'",
        "echo $'a\\'b'; bash -c 'curl x'",
    ],
)
def test_a_rule_holds_in_a_shell_of_its_own(command: str) -> None:
    assert _effects(command, _rule("curl *", "never")) == ("never", "never", "never")
    assert _effect(command, _rule("curl *", "ask"), _rule("*", "auto")) == "ask"


@pytest.mark.parametrize(
    "command",
    [
        "bash -euo pipefail run.sh 'curl x'",
        "bash run.sh -c 'curl x'",
        "bash -euo pipefail -c 'ls' 'curl x'",
        "bash -euo pipefail run.sh <<'SH'\ncurl x\nSH",
        "bash - run.sh <<'SH'\ncurl x\nSH",
        "bash -euo pipefail -c 'cat > f' <<'SH'\ncurl x\nSH",
        "bash --rcfile 'curl x'",
        "git commit -m \"bash -euo pipefail -c 'curl x'\"",
        "[[ -f a ]] && echo 'curl x'",
        "echo $'curl x'",
    ],
)
def test_what_it_does_not_run_is_not_refused(command: str) -> None:
    assert _effects(command, _rule("curl *", "never")) == ("ask", "auto", "auto")


def test_options_make_no_difference_to_an_auto_rule() -> None:
    """A rule for the shell doesn't cover its script, with options as without them."""
    for call in ("bash -c 'npm test'", "bash -euo pipefail -c 'npm test'"):
        assert split_command(call, ("posix",)).allow_texts == (call, "npm test")
        assert _effect(call, _rule("bash *", "auto")) == "ask"
        assert _effect(call, _rule("bash *", "auto"), _rule("npm test", "auto")) == "auto"


def test_what_is_dangerous_is_seen_there_too(tmp_path: Path) -> None:
    classifier = DecisionClassifier(Boundary(workspace_root=tmp_path))
    for call in ("bash -c", "bash -euo pipefail -c", "bash -O extglob -c", "$SHELL -c"):
        asked = {"command": f"{call} 'rm -rf /etc'"}
        request = DecisionRequest(tool_name="shell", arguments=asked, is_mutation=True)
        assert classifier.classify(request).decision_class is DecisionClass.C


def test_the_words_of_a_call() -> None:
    call = shell_call("bash", ["-euo", "pipefail", "+x", "-c", "ls", "name"])
    assert (call.script, call.operands, call.named) == ("ls", ("name",), ("pipefail",))
    assert "e" in call.letters and "x" not in call.letters
    assert shell_call("bash", ["-o"]).script is None  # it shows its options
    assert shell_call("bash", ["-c"]).script is None
    assert not shell_call("bash", ["-c"]).reads_its_script
    assert shell_call("bash", ["-eo", "pipefail"]).reads_its_script
    assert shell_call("zsh", ["-opipefail", "-c", "ls"]).script == "ls"
